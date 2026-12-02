"""「最新のモデル」を決める一覧ファイル (models/latest.json) を読み、モデルを取得する。
ブラウザに配るモデルのファイル名 (browser_file_name) も、ここで決める。

どの版を配るかは、リポジトリの一覧ファイルを PR で更新して決める (Releases に新しい版を出した
だけでは配らない。docs/decisions.md)。書式は docs/publish-model.md の「一覧ファイル」。

- 読む側は、書式が正しくない・知らない書式の版 (schema)・このリポジトリの Releases 以外を指す url の
  一覧ファイルを断る (ManifestError)。断ったときは、切り替えずに今のモデルを使い続ける。
- クラス名は一覧ファイルの names から分かるので、onnxruntime がなくても読める。
- 取得 (download) は requests.Session を注入できる。テストは偽のセッションで行う。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

log = logging.getLogger(__name__)

# 読める書式の版。読み方が変わる変更をしたときだけ上げる
# (項目を足すだけなら上げない。読む側は、知らない項目を無視する)
SCHEMA = 1
# サーバーが一覧ファイルを取りに行く URL。main に入った時点で配られる
# (GitHub の API は使わない。raw.githubusercontent.com は数分キャッシュされるので、少し遅れる)
DEFAULT_MANIFEST_URL = "https://raw.githubusercontent.com/hidezoh/poopcam/main/models/latest.json"
# 一覧ファイルの url は、このリポジトリの Releases だけを指す
RELEASES_URL_PREFIX = "https://github.com/hidezoh/poopcam/releases/download/"
# 取得するモデルの大きさの上限 (ラズパイの SD カードと通信量のため。今のモデルは約 12MB)
MAX_MODEL_BYTES = 100 * 1024 * 1024

# name はファイル名 (<name>-v<version>.onnx など) にも使うので、英小文字・数字・ハイフンだけにする
_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TILES = re.compile(r"none|[1-9][0-9]*x[1-9][0-9]*")
_URL_SEGMENT = re.compile(r"[A-Za-z0-9._-]+")


class ManifestError(ValueError):
    """一覧ファイルを使えない。読む側は切り替えずに、今のモデルを使い続ける。"""


class UnsupportedSchemaError(ManifestError):
    """知らない書式の版 (schema)。新しい poopcam に合わせて書かれた一覧ファイル。"""


class DownloadError(RuntimeError):
    """モデルなどを取得できなかった (通信が切れた・ハッシュや大きさが違う・大きすぎる)。

    content_mismatch: 最後まで受け取れたのに、中身 (ハッシュ・大きさ) が違った。
    通信の失敗と違い、取り直しても同じなので、呼ぶ側は同じ版を取得し直さなくてよい。
    """

    def __init__(self, message: str, *, content_mismatch: bool = False) -> None:
        super().__init__(message)
        self.content_mismatch = content_mismatch


@dataclass(frozen=True)
class ModelManifest:
    """一覧ファイルの中身 (書式の版 1)。"""

    name: str  # モデルの名前 (例: poop-overhead)。カメラのメーカー名・商品名を入れない
    version: int  # 版 (1 から)
    label: str  # 画面に出す日本語の表示名 (用途で表す)
    url: str  # このリポジトリの Releases のファイル
    sha256: str  # 64 桁の 16 進 (小文字)
    size: int  # バイト数
    names: tuple[str, ...]  # クラス名 (クラスの番号の順)
    target_classes: tuple[str, ...]  # 知らせる対象にするクラス (names の中から)
    # 勧める使い方 (例: {"tiles": "4x2"})。カメラによって変わるので、使う側の設定は上書きしない
    recommended: dict[str, Any] = field(default_factory=dict)


def parse_manifest(data: Any, *, url_prefix: str = RELEASES_URL_PREFIX) -> ModelManifest:
    """一覧ファイルの JSON (dict) を確かめて ModelManifest にする。

    url_prefix は、url が指してよい場所 (末尾は /)。既定はこのリポジトリの Releases。
    テストで、手元に置いたモデルを指す一覧ファイルを読むときだけ差し替える。
    """
    if not isinstance(data, dict):
        raise ManifestError("一覧ファイルが JSON のオブジェクトではありません")
    schema = data.get("schema")
    if not _is_int(schema):
        raise ManifestError("schema (書式の版) が整数ではありません")
    if schema != SCHEMA:
        raise UnsupportedSchemaError(f"知らない書式の版です (schema {schema}。読めるのは {SCHEMA})")

    name = _require_str(data, "name")
    if not _NAME.fullmatch(name):
        raise ManifestError(f"name は英小文字・数字・ハイフンだけにしてください: {name!r}")
    version = _require_int(data, "version")
    label = _require_str(data, "label")
    url = _require_str(data, "url")
    check_model_url(url, url_prefix)
    sha256 = _require_str(data, "sha256")
    if not _SHA256.fullmatch(sha256):
        raise ManifestError("sha256 は 64 桁の 16 進 (小文字) にしてください")
    size = _require_int(data, "size")
    if size > MAX_MODEL_BYTES:
        raise ManifestError(f"モデルが大きすぎます ({size} バイト。上限は {MAX_MODEL_BYTES})")
    names = _require_str_list(data, "names")
    if len(set(names)) != len(names):
        raise ManifestError(f"names に同じクラス名があります: {names}")
    target_classes = _require_str_list(data, "target_classes")
    unknown = sorted(set(target_classes) - set(names))
    if unknown:
        raise ManifestError(f"target_classes に、names にないクラスがあります: {unknown}")
    recommended = data.get("recommended", {})
    if not isinstance(recommended, dict):
        raise ManifestError("recommended は JSON のオブジェクトにしてください")
    tiles = recommended.get("tiles")
    if tiles is not None and not (isinstance(tiles, str) and _TILES.fullmatch(tiles)):
        raise ManifestError(f"recommended.tiles は 4x2 の形か none にしてください: {tiles!r}")

    return ModelManifest(
        name=name, version=version, label=label, url=url, sha256=sha256, size=size,
        names=tuple(names), target_classes=tuple(target_classes), recommended=dict(recommended),
    )


def load_manifest(path: Path, *, url_prefix: str = RELEASES_URL_PREFIX) -> ModelManifest:
    """手元の一覧ファイルを読む。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ManifestError(f"一覧ファイルを読めません ({path}): {e}") from e
    return parse_manifest(data, url_prefix=url_prefix)


def check_model_url(url: str, url_prefix: str = RELEASES_URL_PREFIX) -> None:
    """url が url_prefix の下の .onnx を指しているかを確かめる (ほかの場所を指していたら断る)。"""
    if not url.startswith(url_prefix):
        raise ManifestError(f"url がこのリポジトリの Releases を指していません: {url}")
    segments = url[len(url_prefix):].split("/")
    # クエリ・%・.. などを含む url は、見た目と違う場所を指しうるので断る
    if any(s in (".", "..") or not _URL_SEGMENT.fullmatch(s) for s in segments):
        raise ManifestError(f"url に使えない文字か、.. があります: {url}")
    if not segments[-1].endswith(".onnx"):
        raise ManifestError(f"url が .onnx のファイルを指していません: {url}")


def browser_file_name(name: str | None, version: int | None, sha256: str) -> str:
    """ブラウザに配るモデルのファイル名 (vendor/models/ の下。vendor/model.json の url が指す)。

    版ごとに名前を変え、model.json とモデルの組み合わせがずれないようにする (#40)。
    一覧ファイルの版は <name>-v<version>.onnx、名前のない手元のモデルは
    local-<SHA-256 の先頭 16 桁>.onnx (ファイル名・パスは出さない)。
    scripts/prepare_web.py (公開版) と poopcam-server (サーバーが配る PWA) が同じ名前を使う。
    """
    if name is not None and version is not None:
        if not _NAME.fullmatch(name) or not _is_int(version) or version < 1:
            raise ValueError(f"モデルの名前か版が正しくありません: {name!r} v{version!r}")
        return f"{name}-v{version}.onnx"
    if not _SHA256.fullmatch(sha256):
        raise ValueError("sha256 は 64 桁の 16 進 (小文字) にしてください")
    return f"local-{sha256[:16]}.onnx"


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(
    url: str,
    dest: Path,
    sha256: str,
    *,
    size: int | None = None,
    session: requests.Session | None = None,
    retries: int = 4,
    timeout: float = 120.0,
) -> None:
    """url を dest に取得し、SHA-256 (と、分かっていれば大きさ) を確かめる。

    <dest>.part に書いて、確かめてから名前を変える (途中で切れたファイルを使わないため)。
    通信が途中で切れることがあるので、一致しなければ数回やり直す。
    大きさが size (なければ MAX_MODEL_BYTES) を超えたら、やり直さずに止める。
    """
    session = session or requests.Session()
    dest = Path(dest)
    tmp = dest.with_name(dest.name + ".part")
    limit = size if size is not None else MAX_MODEL_BYTES
    try:
        for attempt in range(1, retries + 1):
            mismatch = False
            try:
                digest, written = _fetch(session, url, tmp, limit, timeout)
            except _TooLargeError:
                raise DownloadError(
                    f"{dest.name} が大きすぎます ({limit} バイトを超えました)",
                    content_mismatch=True,
                ) from None
            except (requests.RequestException, OSError) as e:
                reason = f"通信エラー: {e}"
            else:
                mismatch = True
                if size is not None and written != size:
                    reason = f"大きさが違います ({written} バイト。{size} バイトのはず)"
                elif digest != sha256:
                    reason = "ハッシュが一致しません"
                else:
                    tmp.replace(dest)
                    return
            log.warning("%s: %s (%d/%d)", dest.name, reason, attempt, retries)
        raise DownloadError(
            f"{dest.name} を取得できませんでした"
            " (通信が不安定か、配信元のファイルが変わっています)",
            content_mismatch=mismatch,
        )
    finally:
        tmp.unlink(missing_ok=True)


class _TooLargeError(Exception):
    pass


def _fetch(
    session: requests.Session, url: str, tmp: Path, limit: int, timeout: float
) -> tuple[str, int]:
    h = hashlib.sha256()
    written = 0
    with session.get(url, stream=True, timeout=timeout) as res, tmp.open("wb") as f:
        res.raise_for_status()
        for chunk in res.iter_content(chunk_size=1 << 20):
            written += len(chunk)
            if written > limit:
                raise _TooLargeError
            h.update(chunk)
            f.write(chunk)
    return h.hexdigest(), written


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"{key} がないか、空です")
    return value


def _require_int(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    if not _is_int(value) or value < 1:
        raise ManifestError(f"{key} は 1 以上の整数にしてください")
    return value


def _require_str_list(data: dict[str, Any], key: str) -> list[str]:
    value = data.get(key)
    if (not isinstance(value, list) or not value
            or not all(isinstance(v, str) and v for v in value)):
        raise ManifestError(f"{key} は、空でない文字列の配列にしてください")
    return value
