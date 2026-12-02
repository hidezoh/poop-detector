"""サーバー版 (poopcam-server と poopcam) が、一覧ファイルの最新のモデルに、再起動せずに切り替える。

MODEL_UPDATE=auto のとき、起動時と MODEL_UPDATE_INTERVAL_SEC ごとに、一覧ファイル
(MODEL_MANIFEST_URL) を確かめる。

1. 一覧ファイルを取得し、書式を確かめる (model_manifest.parse_manifest)。知らない schema や、
   このリポジトリの Releases 以外を指す url なら、何もしない。
2. 今のモデルと SHA-256 が同じなら、何もしない。
3. TARGET_CLASSES が一覧ファイルの names にすべてなければ、取得せずに何もしない
   (例: ["dog"] のまま、dog のないモデルに変えると、何も検出しなくなる)。
4. <MODEL_UPDATE_DIR>/<name>-v<version>.onnx に取得する
   (.part に書き、SHA-256 と大きさを確かめてから名前を変える。model_manifest.download)。
5. 新しい検出器を作り、モデルのクラス名が一覧ファイルの names と同じかを確かめ、1 回試しに推論する
   (入力の大きさが INPUT_SIZE と違う固定のモデルは、作るときではなく推論のときに失敗するため)。
   タイルの分け方 (DETECT_ROI・DETECT_TILE_*) は .env の値で包み直す。
   一覧ファイルの recommended は、ログに出すだけ。
6. pipeline.detector を差し替える。実行中の推論は、古いセッションで最後まで終わる。
7. 取得したモデルは、今のものと 1 つ前のものだけを残す (SD カードの容量のため)。
   どれを取得したかは <MODEL_UPDATE_DIR>/model-update.json に書き、ここに書いたファイルだけを消す
   (手で置いたモデルは消さない)。

どこで失敗しても、警告のログを出し、今のモデルで検出を続ける。
準備 (prepare: 取得とセッションの作成。数秒かかる) と、差し替え (activate: 参照の付け替え) を
分けてある。スマホモードは asyncio.to_thread で準備し (run_async)、ラズパイモードは別のスレッドで
準備して、メインループの切れ目で差し替える (start_background と apply_pending)。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import requests

from poopcam import model_manifest
from poopcam.model_manifest import (
    DownloadError,
    ManifestError,
    ModelManifest,
    download,
    file_sha256,
)

if TYPE_CHECKING:
    from poopcam.config import Settings
    from poopcam.detector import AnyDetector
    from poopcam.pipeline import DetectionPipeline

log = logging.getLogger(__name__)

# どのモデルを取得したかの記録 (MODEL_UPDATE_DIR の中)
STATE_FILE = "model-update.json"
# 一覧ファイルの大きさの上限 (今は 500 バイトほど)。大きすぎる応答で、メモリを使い切らない
MAX_MANIFEST_BYTES = 64 * 1024
MANIFEST_TIMEOUT_SEC = 30.0
# 取得したモデルのファイル名 (<name>-v<version>.onnx)。消すのは、この形で、記録にあるファイルだけ
_DOWNLOADED_FILE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*-v[1-9][0-9]*\.onnx")

BuildDetector = Callable[["Settings", Path], "AnyDetector"]


@dataclass(frozen=True)
class ModelInfo:
    """使っているモデル。

    source は、一覧ファイルの版なら release、MODEL_PATH (手元のモデル) なら local。
    """

    source: Literal["release", "local"]
    name: str | None = None
    version: int | None = None
    label: str | None = None
    sha256: str | None = None
    file: Path | None = None
    names: tuple[str, ...] = ()

    def public(self) -> dict[str, Any]:
        """/api/health に出す形。トークンなしで見えるので、ファイルのパスは出さない。"""
        return {"source": self.source, "name": self.name, "version": self.version,
                "label": self.label}

    def describe(self) -> str:
        """ログに出す名前。"""
        if self.source == "release":
            return f"{self.name} v{self.version}"
        return f"手元のモデル ({self.file.name if self.file else '不明'})"


@dataclass(frozen=True)
class PreparedModel:
    """取得して、セッションまで作ったモデル。activate で差し替える。"""

    info: ModelInfo
    detector: AnyDetector
    recommended: dict[str, Any] = field(default_factory=dict)


def _default_build(settings: Settings, path: Path) -> AnyDetector:
    from poopcam.main import build_detector  # main がこのモジュールを読むので、ここで読む

    return build_detector(settings, path)


class ModelUpdater:
    """使っているモデルを覚え、MODEL_UPDATE=auto なら、一覧ファイルの版に切り替える。

    session: 一覧ファイルとモデルの取得に使う (テストは偽のセッションを渡す)。
    url_prefix: 一覧ファイルの url が指してよい場所。既定は、このリポジトリの Releases。
        手元に置いた一覧ファイルとモデルで試すときだけ、差し替える。
    build: モデルのファイルから検出器を作る (既定は main.build_detector。
        タイルの分け方も、.env の値で包む)。
    """

    def __init__(self, settings: Settings, *, build: BuildDetector | None = None,
                 session: requests.Session | None = None, url_prefix: str | None = None) -> None:
        self.settings = settings
        self.enabled = settings.model_update == "auto"
        self.dir = Path(settings.model_update_dir)
        self.manifest_url = settings.model_manifest_url
        self.interval_sec = settings.model_update_interval_sec
        self.url_prefix = url_prefix or model_manifest.RELEASES_URL_PREFIX
        self._build = build or _default_build
        self._session = session or requests.Session()
        self.current = ModelInfo("local", file=Path(settings.model_path))
        # 中身が一覧ファイルと違った版 (ハッシュ・大きさ・クラス名) と、読み込めなかった版の
        # SHA-256。取り直しても同じなので、確かめるたびに取得し直さない (再起動すると、もう一度試す)
        self._rejected: set[str] = set()
        self._pending: PreparedModel | None = None
        self._lock = threading.Lock()

    # ---- 起動時 ----

    def load_initial(self) -> AnyDetector:
        """起動時のモデルを読む。

        off なら MODEL_PATH。auto なら、前に取得したモデル (なければ MODEL_PATH) で動き出し、
        一覧ファイルは、あとで確かめる (起動時にネットワークがなくても、動き出せるように)。
        どちらもなければ、ここで一覧ファイルの版を取得する。
        """
        if self.enabled:
            for entry in self._read_state().values():
                detector = self._load_saved(entry)
                if detector is not None:
                    return detector
        path = Path(self.settings.model_path)
        if not self.enabled or path.exists():
            detector = self._build(self.settings, path)
            # SHA-256 は、読み込んだときのものを覚える。サーバーが PWA に配るモデルが、使っている
            # モデルと同じかを確かめるため (読み込んだあとにファイルを置き換えても、配らない)
            self.current = ModelInfo("local", file=path, names=_class_names(detector),
                                     sha256=_sha256_or_none(path))
            return detector
        log.warning("MODEL_PATH のモデル (%s) も、前に取得したモデルもないので、"
                    "一覧ファイルの版を取得します", path)
        prepared = self.prepare()
        if prepared is None:
            raise FileNotFoundError(
                f"モデルがありません: {path}\n"
                f"一覧ファイル ({self.manifest_url}) の版も使えませんでした"
                " (上の警告を見てください)"
            )
        self.activate(prepared)
        return prepared.detector

    def _load_saved(self, entry: dict[str, Any]) -> AnyDetector | None:
        """記録にある、前に取得したモデルを読む。使えなければ None (警告を出す)。"""
        try:
            info = _entry_to_info(entry, self.dir)
            missing = sorted(set(self.settings.target_classes) - set(info.names))
            if missing:
                log.info("前に取得した %s には、TARGET_CLASSES のクラス %s がないので使いません",
                         info.describe(), missing)
                return None
            if file_sha256(info.file) != info.sha256:
                raise ManifestError("ファイルが壊れています (SHA-256 が記録と違います)")
            detector = self._build(self.settings, info.file)
            try_inference(detector, self.settings.input_size)  # INPUT_SIZE を変えたときのため
        except Exception as e:  # noqa: BLE001 — 使えなければ、次の候補で動き出す
            log.warning("前に取得したモデルを使えません: %s", e)
            return None
        self.current = info
        log.info("前に取得したモデル %s (%s) で動き出します", info.describe(), info.label)
        return detector

    # ---- 確かめて準備する (別のスレッドで呼ぶ) ----

    def prepare(self) -> PreparedModel | None:
        """一覧ファイルを確かめ、新しい版があれば取得して検出器を作る。切り替えないときは None。

        どこで失敗しても例外を投げず、警告のログを出して None を返す (今のモデルで検出を続ける)。
        """
        try:
            return self._prepare()
        except Exception as e:  # noqa: BLE001 — 何があっても検出を止めない
            log.warning("モデルを更新できませんでした。今のモデル (%s) で検出を続けます: %s",
                        self.current.describe(), e)
            return None

    def _prepare(self) -> PreparedModel | None:
        manifest = self.fetch_manifest()
        current = self._with_sha256(self.current)
        if manifest.sha256 == current.sha256:
            if current.source != "release":
                # MODEL_PATH に、一覧ファイルと同じモデルを手で置いていた
                current = self._update_current(current, source="release", name=manifest.name,
                                               version=manifest.version, label=manifest.label)
            log.info("モデルは最新です (%s)", current.describe())
            return None
        new = f"{manifest.name} v{manifest.version}"
        missing = sorted(set(self.settings.target_classes) - set(manifest.names))
        if missing:
            log.warning("一覧ファイルの %s には、TARGET_CLASSES のクラス %s がないので、"
                        "切り替えません (モデルのクラス: %s。.env の TARGET_CLASSES を"
                        "見直してください)", new, missing, list(manifest.names))
            return None
        if manifest.sha256 in self._rejected:
            log.info("一覧ファイルの %s は、前に中身が違ったか、読み込めなかったので、"
                     "取得し直しません (再起動すると、もう一度試します)", new)
            return None

        dest = self.dir / f"{manifest.name}-v{manifest.version}.onnx"
        downloaded = not (dest.is_file() and file_sha256(dest) == manifest.sha256)
        if downloaded:
            log.info("新しいモデル %s (%s) を取得します (%.1f MB)", new, manifest.label,
                     manifest.size / 1e6)
            self.dir.mkdir(parents=True, exist_ok=True)
            try:
                download(manifest.url, dest, manifest.sha256, size=manifest.size,
                         session=self._session)
            except DownloadError as e:
                if e.content_mismatch:
                    self._rejected.add(manifest.sha256)
                raise
        try:
            detector = self._build(self.settings, dest)
            names = _class_names(detector)
            if names != manifest.names:
                raise ManifestError(
                    f"モデルのクラス名 {list(names)} が、一覧ファイルの names"
                    f" {list(manifest.names)} と違います"
                )
            try_inference(detector, self.settings.input_size)
        except Exception:
            # 取得できたのに使えない版は、取得し直さない。記録にないファイルは残さない
            self._rejected.add(manifest.sha256)
            if downloaded and dest.name not in self._recorded_files():
                dest.unlink(missing_ok=True)
            raise
        info = ModelInfo("release", manifest.name, manifest.version, manifest.label,
                         manifest.sha256, dest, manifest.names)
        return PreparedModel(info, detector, dict(manifest.recommended))

    def fetch_manifest(self) -> ModelManifest:
        """一覧ファイルを取得して確かめる (GitHub の API は使わない)。"""
        body = bytearray()
        with self._session.get(self.manifest_url, stream=True,
                               timeout=MANIFEST_TIMEOUT_SEC) as res:
            res.raise_for_status()
            for chunk in res.iter_content(chunk_size=16 * 1024):
                body += chunk
                if len(body) > MAX_MANIFEST_BYTES:
                    raise ManifestError(
                        f"一覧ファイルが大きすぎます ({MAX_MANIFEST_BYTES} バイトを超えました)")
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ManifestError(f"一覧ファイルが JSON ではありません: {e}") from e
        return model_manifest.parse_manifest(data, url_prefix=self.url_prefix)

    def _with_sha256(self, current: ModelInfo) -> ModelInfo:
        """SHA-256 の分かった current。MODEL_PATH のモデルは、はじめて比べるときに計算する。"""
        if current.sha256 is not None or current.file is None:
            return current
        try:
            sha256 = file_sha256(current.file)
        except OSError:
            return current
        return self._update_current(current, sha256=sha256)

    def _update_current(self, expected: ModelInfo, **changes: Any) -> ModelInfo:
        """準備のスレッドから current を書き換える。その間に差し替わっていたら、書き換えない。"""
        updated = replace(expected, **changes)
        with self._lock:
            if self.current is expected:
                self.current = updated
        return updated

    # ---- 差し替える ----

    def activate(self, prepared: PreparedModel,
                 pipeline: DetectionPipeline | None = None) -> None:
        """準備したモデルに差し替え、記録を書き、古いファイルを消す。"""
        with self._lock:
            old, self.current = self.current, prepared.info
        if pipeline is not None:
            pipeline.detector = prepared.detector  # 実行中の推論は、古いセッションで終わる
        log.info("モデルを切り替えました: %s → %s (%s)", old.describe(), prepared.info.describe(),
                 prepared.info.label)
        tiles = prepared.recommended.get("tiles")
        s = self.settings
        if tiles and tiles != f"{s.detect_tile_cols}x{s.detect_tile_rows}":
            log.info("このモデルは、タイルの分け方 %s を勧めています (今の設定は %dx%d。"
                     ".env の DETECT_TILE_COLS / DETECT_TILE_ROWS で変えます)",
                     tiles, s.detect_tile_cols, s.detect_tile_rows)
        try:
            self._record(prepared.info)
        except Exception as e:  # noqa: BLE001 — 記録を書けなくても、差し替えたモデルで続ける
            log.warning("取得したモデルの記録を書けませんでした"
                        " (次の起動では MODEL_PATH で動き出します): %s", e)

    def _record(self, new: ModelInfo) -> None:
        """記録を「今のもの」と「1 つ前のもの」にし、記録から外れたファイルを消す。"""
        before = list(self._read_state().values())  # 今のもの、1 つ前のものの順
        previous = next((e for e in before if e["file"] != new.file.name), None)
        entries = {"active": _info_to_entry(new)}
        if previous is not None:
            entries["previous"] = previous
        tmp = self.dir / (STATE_FILE + ".tmp")
        tmp.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.dir / STATE_FILE)
        keep = {e["file"] for e in entries.values()}
        model_path = Path(self.settings.model_path).resolve()
        for entry in before:
            target = self.dir / entry["file"]
            if entry["file"] not in keep and target.resolve() != model_path:
                target.unlink(missing_ok=True)
                log.info("古いモデルのファイルを消しました: %s", entry["file"])

    def _read_state(self) -> dict[str, dict[str, Any]]:
        """記録 ({"active": ..., "previous": ...}) を読む。ない・壊れているときは空。"""
        path = self.dir / STATE_FILE
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            log.warning("取得したモデルの記録を読めません (%s): %s", path, e)
            return {}
        if not isinstance(data, dict):
            return {}
        # ファイル名が、取得したモデルの形のものだけを使う (ほかのファイルは消さない)
        return {k: data[k] for k in ("active", "previous")
                if isinstance(data.get(k), dict) and isinstance(data[k].get("file"), str)
                and _DOWNLOADED_FILE.fullmatch(data[k]["file"])}

    def _recorded_files(self) -> set[str]:
        return {e["file"] for e in self._read_state().values()}

    # ---- 背景で確かめる ----

    async def run_async(self, pipeline: DetectionPipeline) -> None:
        """スマホモード: 起動時と interval ごとに確かめる (FastAPI の lifespan から動かす)。

        取得とセッションの作成は、イベントループを止めないように、スレッドで行う。
        """
        while True:
            prepared = await asyncio.to_thread(self.prepare)
            if prepared is not None:
                self.activate(prepared, pipeline)
            await asyncio.sleep(self.interval_sec)

    def start_background(self, stop_event: threading.Event) -> threading.Thread:
        """ラズパイモード: 別のスレッドで、起動時と interval ごとに確かめる。

        準備できたモデルは取っておき、メインループが、コマの切れ目で apply_pending を呼んで
        差し替える。
        """
        def loop() -> None:
            while not stop_event.is_set():
                prepared = self.prepare()
                if prepared is not None:
                    with self._lock:
                        self._pending = prepared
                stop_event.wait(self.interval_sec)

        thread = threading.Thread(target=loop, name="model-update", daemon=True)
        thread.start()
        return thread

    def apply_pending(self, pipeline: DetectionPipeline) -> bool:
        """準備できたモデルがあれば差し替える (メインループの切れ目で呼ぶ)。差し替えたら True。"""
        with self._lock:
            prepared, self._pending = self._pending, None
        if prepared is None:
            return False
        self.activate(prepared, pipeline)
        return True


def try_inference(detector: Any, input_size: int) -> None:
    """差し替える前に、1 回試しに推論する (失敗したら例外)。

    入力の大きさが固定のモデルは、INPUT_SIZE と違っても、作るときには失敗せず、推論のときに
    失敗する (例: INPUT_SIZE=320 で、入力が 640 のモデル)。差し替えてから失敗すると、
    ラズパイの監視ループが止まり、サーバーの検出がすべて失敗するので、先に確かめる。
    タイルに分けるときも、中の検出器で 1 回だけ推論する。
    """
    inner = getattr(detector, "detector", detector)
    inner.detect(np.zeros((input_size, input_size, 3), dtype=np.uint8))


def _class_names(detector: Any) -> tuple[str, ...]:
    return tuple(getattr(detector, "class_names", None) or ())


def _sha256_or_none(path: Path) -> str | None:
    try:
        return file_sha256(path)
    except OSError:
        return None


def _info_to_entry(info: ModelInfo) -> dict[str, Any]:
    return {"name": info.name, "version": info.version, "label": info.label,
            "sha256": info.sha256, "file": info.file.name, "names": list(info.names)}


def _entry_to_info(entry: dict[str, Any], directory: Path) -> ModelInfo:
    names = entry.get("names")
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ManifestError("記録のクラス名が正しくありません")
    return ModelInfo("release", entry.get("name"), entry.get("version"), entry.get("label"),
                     entry.get("sha256"), directory / entry["file"], tuple(names))
