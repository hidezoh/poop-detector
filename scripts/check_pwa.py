"""公開版の PWA が、一覧ファイルの版になっているかを確かめる。

docs/deploy-cloudflare.md の「確かめること」を自動にしたもの。

    python scripts/check_pwa.py --dir <作業フォルダ>/site   # 公開する前: 公開用のフォルダ
    PWA_URL=<公開版の URL> python scripts/check_pwa.py      # 公開したあと: 公開版

確かめること:
- vendor/model.json の名前・版・SHA-256 が、一覧ファイル (models/latest.json) と同じで、url が
  その版のモデル (models/<名前>-v<版>.onnx。版ごとに URL を変える。#40) を指す
- そのモデル (vendor/models/<名前>-v<版>.onnx) の SHA-256 が、一覧ファイルと同じ
- sw.js が、手元の web-camera/sw.js と同じ (静的ファイルが、この版に替わっている)
- ONNX Runtime Web の wasm がある。公開版では Content-Type が application/wasm
- 公開版では、deploy/cloudflare/_headers のヘッダー (COOP / COEP など) が付き、api/health が 404
  (PWA が「サーバーなし」と判断する)
- 公開用のフォルダでは、_headers が deploy/cloudflare/_headers と同じ

公開版の URL はアカウントのサブドメインを含むので、ログに出さない (公開リポジトリの Actions の
ログは、誰でも読める)。URL は引数ではなく環境変数で受け取り、表示するのはパスだけにする。
通信の失敗も、例外の種類だけを出す (requests の例外の文字列は URL を含むため)。
公開の直後は前の版が返ることがあるので、合わなければ間をあけて確かめ直す。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

import requests

ROOT = Path(__file__).resolve().parents[1]
# パッケージを入れていない環境 (GitHub Actions など) でも、一覧ファイルを読む処理を使えるようにする
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from poopcam.model_manifest import ManifestError, browser_file_name, load_manifest  # noqa: E402

MANIFEST = ROOT / "models" / "latest.json"
SW = ROOT / "web-camera" / "sw.js"
HEADERS_FILE = ROOT / "deploy" / "cloudflare" / "_headers"
WASM = "vendor/ort/ort-wasm-simd-threaded.wasm"
TIMEOUT_SEC = 30
LOCAL_HOSTS = {"localhost", "127.0.0.1"}


@dataclass(frozen=True)
class Fetched:
    status: int
    body: bytes = b""
    headers: Mapping[str, str] = field(default_factory=dict)


class Site(Protocol):
    remote: bool

    def get(self, path: str, *, body: bool = True) -> Fetched: ...


class FetchError(Exception):
    """取得できなかった。メッセージに URL を含めない。"""


class DirSite:
    """公開用のフォルダ (build-site.sh が作る site/)。"""

    remote = False

    def __init__(self, root: Path) -> None:
        self.root = root

    def get(self, path: str, *, body: bool = True) -> Fetched:
        p = self.root / path
        if not p.is_file():
            return Fetched(404)
        return Fetched(200, p.read_bytes() if body else b"")


class UrlSite:
    """公開版。URL は表示しない。"""

    remote = True

    def __init__(self, base_url: str, session: requests.Session) -> None:
        self.base_url = base_url.rstrip("/")
        self.session = session

    def get(self, path: str, *, body: bool = True) -> Fetched:
        try:
            # body=False は、大きなファイル (wasm) の本文を読まずに、ヘッダーだけ見る
            with self.session.get(f"{self.base_url}/{path}", stream=True,
                                  timeout=TIMEOUT_SEC) as r:
                content = r.content if body else b""
                return Fetched(r.status_code, content, r.headers)
        except requests.RequestException as e:
            # 例外の文字列は URL を含むので、種類だけを出す
            raise FetchError(f"/{path} を取得できません ({type(e).__name__})") from None


def parse_headers_file(text: str, rule: str = "/*") -> dict[str, str]:
    """Cloudflare の _headers から、rule (既定はすべてのパス) に付けるヘッダーを読む。"""
    headers: dict[str, str] = {}
    current = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            current = line.strip()
        elif current == rule:
            name, sep, value = line.strip().partition(":")
            if not sep:
                raise ValueError(f"_headers の行が「名前: 値」ではありません: {line.strip()!r}")
            headers[name.strip()] = value.strip()
    return headers


@dataclass(frozen=True)
class Expected:
    name: str
    version: int
    sha256: str
    model_url: str  # vendor/model.json の url (vendor/ からの相対。models/<名前>-v<版>.onnx)
    sw_sha256: str
    headers_file: bytes
    headers: Mapping[str, str]  # 公開版のすべてのパスに付いているべきヘッダー


def expected(manifest_path: Path | None = None, sw_path: Path | None = None,
             headers_path: Path | None = None) -> Expected:
    """確かめる相手 (一覧ファイル・手元の sw.js・_headers)。省略するとリポジトリのもの。"""
    m = load_manifest(manifest_path or MANIFEST)
    headers_file = (headers_path or HEADERS_FILE).read_bytes()
    return Expected(
        name=m.name, version=m.version, sha256=m.sha256,
        model_url="models/" + browser_file_name(m.name, m.version, m.sha256),
        sw_sha256=hashlib.sha256((sw_path or SW).read_bytes()).hexdigest(),
        headers_file=headers_file,
        headers=parse_headers_file(headers_file.decode("utf-8")),
    )


def _get_ok(site: Site, path: str, problems: list[str], *, body: bool = True) -> Fetched | None:
    r = site.get(path, body=body)
    if r.status != 200:
        problems.append(f"/{path} が {r.status} です (200 のはず)")
        return None
    return r


def check_site(site: Site, exp: Expected) -> tuple[list[str], list[str]]:
    """(確かめられたこと, 合っていないこと) を返す。取得できなければ FetchError。"""
    ok: list[str] = []
    problems: list[str] = []

    r = _get_ok(site, "vendor/model.json", problems)
    if r is not None:
        try:
            info = json.loads(r.body)
        except ValueError:
            info = None
        if not isinstance(info, dict):
            problems.append("/vendor/model.json が JSON のオブジェクトではありません")
        else:
            diffs = [f"{key} {info.get(key)!r} (一覧ファイルは {want!r})"
                     for key, want in (("name", exp.name), ("version", exp.version),
                                       ("sha256", exp.sha256), ("source", "release"),
                                       ("url", exp.model_url))
                     if info.get(key) != want]
            if diffs:
                problems.append("/vendor/model.json が一覧ファイルと違います: " + "、".join(diffs))
            else:
                ok.append(f"/vendor/model.json は {exp.name} v{exp.version}")

    model_path = f"vendor/{exp.model_url}"
    r = _get_ok(site, model_path, problems)
    if r is not None:
        digest = hashlib.sha256(r.body).hexdigest()
        if digest != exp.sha256:
            problems.append(f"/{model_path} の SHA-256 が {digest} です "
                            f"(一覧ファイルは {exp.sha256})")
        else:
            ok.append(f"/{model_path} の SHA-256 は一覧ファイルと同じ ({digest[:12]}…)")

    r = _get_ok(site, "sw.js", problems)
    if r is not None:
        if hashlib.sha256(r.body).hexdigest() != exp.sw_sha256:
            problems.append("/sw.js が手元の web-camera/sw.js と違います (前の版のまま?)")
        else:
            ok.append("/sw.js は手元の web-camera/sw.js と同じ")

    r = _get_ok(site, WASM, problems, body=False)
    if r is not None:
        ctype = r.headers.get("Content-Type", "")
        if site.remote and not ctype.startswith("application/wasm"):
            problems.append(f"/{WASM} の Content-Type が {ctype!r} です (application/wasm のはず)")
        else:
            ok.append(f"/{WASM} がある" + (" (application/wasm)" if site.remote else ""))

    if site.remote:
        r = _get_ok(site, "", problems, body=False)
        if r is not None:
            wrong = [f"{name}: {r.headers.get(name)!r} ({want!r} のはず)"
                     for name, want in exp.headers.items() if r.headers.get(name) != want]
            if wrong:
                problems.append("/ のヘッダーが _headers と違います: " + "、".join(wrong))
            else:
                ok.append("/ に _headers のヘッダー (COOP / COEP など) が付いている")
        status = site.get("api/health", body=False).status
        if status != 404:
            problems.append(f"/api/health が {status} です (404 のはず。PWA が「サーバーなし」と"
                            "判断できない)")
        else:
            ok.append("/api/health は 404")
    else:
        r = _get_ok(site, "_headers", problems)
        if r is not None:
            if r.body != exp.headers_file:
                problems.append("/_headers が deploy/cloudflare/_headers と違います")
            else:
                ok.append("/_headers は deploy/cloudflare/_headers と同じ")
    return ok, problems


def check_with_retry(site: Site, exp: Expected, *, attempts: int, interval: float,
                     sleep: Callable[[float], None] = time.sleep) -> bool:
    """合うまで、attempts 回まで確かめる。合えば True。"""
    for i in range(1, attempts + 1):
        try:
            ok, problems = check_site(site, exp)
        except FetchError as e:
            ok, problems = [], [str(e)]
        if not problems:
            for line in ok:
                print(f"  ok  {line}")
            return True
        for line in problems:
            print(f"  違う  {line}")
        if i < attempts:
            print(f"  {interval:.0f} 秒後に確かめ直します ({i}/{attempts})")
            sleep(interval)
    return False


def valid_url(url: str) -> bool:
    """公開版の URL は https だけ。手元の wrangler dev で試すため、localhost は http も受ける。"""
    parts = urlsplit(url)
    if parts.scheme == "https":
        return bool(parts.hostname)
    return parts.scheme == "http" and parts.hostname in LOCAL_HOSTS


def main(argv: list[str] | None = None, *, session: requests.Session | None = None,
         sleep: Callable[[float], None] = time.sleep) -> int:
    p = argparse.ArgumentParser(
        description="公開版の PWA が一覧ファイルの版になっているかを確かめる")
    p.add_argument("--dir", type=Path, default=None,
                   help="公開用のフォルダ (site/) を確かめる。省略すると公開版を確かめる")
    p.add_argument("--url-env", default="PWA_URL",
                   help="公開版の URL を読む環境変数 "
                        "(URL をログに出さないため、引数では受け取らない)")
    p.add_argument("--manifest", type=Path, default=MANIFEST, help="一覧ファイル")
    p.add_argument("--attempts", type=int, default=6, help="公開版を確かめる回数 (合うまで)")
    p.add_argument("--interval", type=float, default=10.0, help="確かめ直すまでの秒数")
    args = p.parse_args(argv)

    try:
        exp = expected(args.manifest)
    except ManifestError as e:
        print(f"一覧ファイルを読めません: {e}", file=sys.stderr)
        return 1

    site: Site
    if args.dir is not None:
        print(f"公開用のフォルダを確かめます (一覧ファイルは {exp.name} v{exp.version})")
        site, attempts = DirSite(args.dir), 1
    else:
        url = os.environ.get(args.url_env, "").strip()
        if not valid_url(url):
            # 値は表示しない
            print(f"環境変数 {args.url_env} に、公開版の URL (https://…) を入れてください",
                  file=sys.stderr)
            return 1
        print(f"公開版を確かめます (一覧ファイルは {exp.name} v{exp.version}。URL は表示しません)")
        site, attempts = UrlSite(url, session or requests.Session()), args.attempts

    if check_with_retry(site, exp, attempts=attempts, interval=args.interval, sleep=sleep):
        print("一覧ファイルの版になっています")
        return 0
    print("一覧ファイルの版になっていません", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
