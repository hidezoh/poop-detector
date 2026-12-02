"""scripts/check_pwa.py のテスト。

公開版は偽のセッションで確かめる (実際の Cloudflare には取りに行かない)。
公開版の URL はアカウントのサブドメインを含むので、表示に出ないことも確かめる。
"""

import hashlib
import json
import sys
from pathlib import Path

import pytest
import requests

from poopcam.model_manifest import RELEASES_URL_PREFIX

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_pwa  # noqa: E402

MODEL = b"fake-onnx-model"
DIGEST = hashlib.sha256(MODEL).hexdigest()
SW = b"const VERSION = 'v99';\n"
# 版ごとに変える、モデルの場所 (vendor/ からの相対。model.json の url)
MODEL_URL = "models/poop-test-v3.onnx"
MODEL_PATH = f"vendor/{MODEL_URL}"
HEADERS_FILE = (
    b"# comment\n"
    b"/*\n"
    b"  Cross-Origin-Opener-Policy: same-origin\n"
    b"  Cross-Origin-Embedder-Policy: require-corp\n"
    b"  X-Content-Type-Options: nosniff\n"
)
# 表示に出てはいけない URL (アカウントのサブドメインを含む)
SECRET_URL = "https://poop-camera.secret-subdomain.workers.dev"


@pytest.fixture
def exp_files(tmp_path):
    manifest = tmp_path / "latest.json"
    manifest.write_text(json.dumps({
        "schema": 1,
        "name": "poop-test",
        "version": 3,
        "label": "試験用",
        "url": RELEASES_URL_PREFIX + "poop-test-v3/poop-test.onnx",
        "sha256": DIGEST,
        "size": len(MODEL),
        "names": ["Home", "Poop"],
        "target_classes": ["Poop"],
    }), encoding="utf-8")
    sw = tmp_path / "sw.js"
    sw.write_bytes(SW)
    headers = tmp_path / "_headers"
    headers.write_bytes(HEADERS_FILE)
    return {"manifest_path": manifest, "sw_path": sw, "headers_path": headers}


@pytest.fixture
def exp(exp_files):
    return check_pwa.expected(**exp_files)


def model_json(**override):
    info = {"names": ["Home", "Poop"], "target_classes": ["Poop"], "source": "release",
            "name": "poop-test", "version": 3, "label": "試験用", "sha256": DIGEST,
            "recommended": {}, "url": MODEL_URL}
    info.update(override)
    return json.dumps(info).encode()


def site_files(**override):
    files = {
        "vendor/model.json": model_json(),
        MODEL_PATH: MODEL,
        "sw.js": SW,
        check_pwa.WASM: b"\0asm",
        "_headers": HEADERS_FILE,
    }
    files.update(override)
    return {k: v for k, v in files.items() if v is not None}


def make_dir(root: Path, files: dict[str, bytes]) -> Path:
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body)
    return root


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code = status
        self.content = body
        self.headers = requests.structures.CaseInsensitiveDict(headers or {})

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


GOOD_HEADERS = {
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-embedder-policy": "require-corp",
    "x-content-type-options": "nosniff",
}


class FakeSiteSession:
    """URL のパス → 応答 を返す偽のセッション。routes の値が例外なら投げる。"""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, stream=False, timeout=None):
        assert url.startswith(SECRET_URL + "/")
        path = url[len(SECRET_URL) + 1:]
        self.calls.append(path)
        r = self.routes.get(path)
        if isinstance(r, Exception):
            raise r
        return r or FakeResponse(404, headers=GOOD_HEADERS)


def remote_routes(**override):
    routes = {
        "": FakeResponse(200, b"<html>", GOOD_HEADERS),
        "vendor/model.json": FakeResponse(200, model_json(), GOOD_HEADERS),
        MODEL_PATH: FakeResponse(200, MODEL, GOOD_HEADERS),
        "sw.js": FakeResponse(200, SW, GOOD_HEADERS),
        check_pwa.WASM: FakeResponse(200, b"", {**GOOD_HEADERS,
                                                 "content-type": "application/wasm"}),
        "api/health": FakeResponse(404, b"", GOOD_HEADERS),
    }
    routes.update(override)
    return routes


# --- _headers を読む ---


def test_parse_headers_file():
    assert check_pwa.parse_headers_file(HEADERS_FILE.decode()) == {
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Embedder-Policy": "require-corp",
        "X-Content-Type-Options": "nosniff",
    }


def test_parse_headers_file_only_reads_the_rule():
    text = "/vendor/*\n  Cache-Control: max-age=60\n/*\n  A: 1\n"
    assert check_pwa.parse_headers_file(text) == {"A": "1"}


def test_parse_headers_file_rejects_broken_line():
    with pytest.raises(ValueError):
        check_pwa.parse_headers_file("/*\n  this is broken\n")


# --- 公開用のフォルダ ---


def test_dir_all_ok(tmp_path, exp):
    site = check_pwa.DirSite(make_dir(tmp_path / "site", site_files()))
    ok, problems = check_pwa.check_site(site, exp)
    assert problems == []
    assert any("poop-test v3" in line for line in ok)


@pytest.mark.parametrize("override, expected_text", [
    ({"vendor/model.json": model_json(version=2)}, "version 2"),
    ({"vendor/model.json": model_json(sha256="0" * 64)}, "sha256"),
    ({"vendor/model.json": model_json(source="local")}, "source 'local'"),
    ({"vendor/model.json": b"not json"}, "JSON のオブジェクトではありません"),
    ({MODEL_PATH: b"other-model"}, f"/{MODEL_PATH} の SHA-256"),
    # 以前の置き場所 (vendor/model.onnx) や、ほかの版を指す model.json
    ({"vendor/model.json": model_json(url=None)}, "url None"),
    ({"vendor/model.json": model_json(url="models/poop-test-v2.onnx")}, "url 'models/poop-test-v2"),
    ({"sw.js": b"const VERSION = 'v98';\n"}, "/sw.js が手元"),
    ({"_headers": b"/*\n  A: 1\n"}, "/_headers が"),
    ({MODEL_PATH: None}, f"/{MODEL_PATH} が 404"),
    ({check_pwa.WASM: None}, "ort-wasm-simd-threaded.wasm が 404"),
    ({"_headers": None}, "/_headers が 404"),
])
def test_dir_finds_problems(tmp_path, exp, override, expected_text):
    site = check_pwa.DirSite(make_dir(tmp_path / "site", site_files(**override)))
    _, problems = check_pwa.check_site(site, exp)
    assert len(problems) == 1
    assert expected_text in problems[0]


# --- 公開版 ---


def test_remote_all_ok(exp):
    session = FakeSiteSession(remote_routes())
    ok, problems = check_pwa.check_site(check_pwa.UrlSite(SECRET_URL + "/", session), exp)
    assert problems == []
    assert "/api/health は 404" in ok
    # 公開版では _headers は配信されない (取りに行かない)
    assert "_headers" not in session.calls


@pytest.mark.parametrize("override, expected_text", [
    ({"": FakeResponse(200, b"", {"cross-origin-opener-policy": "same-origin"})},
     "Cross-Origin-Embedder-Policy"),
    ({check_pwa.WASM: FakeResponse(200, b"", {"content-type": "application/octet-stream"})},
     "application/wasm のはず"),
    ({"api/health": FakeResponse(200, b"{}")}, "/api/health が 200"),
    ({"vendor/model.json": FakeResponse(200, model_json(version=2))}, "version 2"),
    ({"sw.js": FakeResponse(200, b"old")}, "前の版のまま"),
])
def test_remote_finds_problems(exp, override, expected_text):
    site = check_pwa.UrlSite(SECRET_URL, FakeSiteSession(remote_routes(**override)))
    _, problems = check_pwa.check_site(site, exp)
    assert len(problems) == 1
    assert expected_text in problems[0]


def test_fetch_error_hides_url(exp):
    err = requests.ConnectionError(f"HTTPSConnectionPool(host='{SECRET_URL[8:]}'): failed")
    site = check_pwa.UrlSite(SECRET_URL, FakeSiteSession(remote_routes(**{"sw.js": err})))
    with pytest.raises(check_pwa.FetchError) as e:
        check_pwa.check_site(site, exp)
    assert str(e.value) == "/sw.js を取得できません (ConnectionError)"
    assert e.value.__cause__ is None and e.value.__suppress_context__


def test_retry_until_new_version(exp, capsys):
    """公開の直後は前の版が返ることがあるので、合うまで確かめ直す。"""
    old = remote_routes(**{"vendor/model.json": FakeResponse(200, model_json(version=2))})
    new = remote_routes()

    class Switching(FakeSiteSession):
        def get(self, url, stream=False, timeout=None):
            self.routes = old if len(sleeps) == 0 else new
            return super().get(url, stream, timeout)

    sleeps = []
    site = check_pwa.UrlSite(SECRET_URL, Switching(old))
    assert check_pwa.check_with_retry(site, exp, attempts=3, interval=5, sleep=sleeps.append)
    assert sleeps == [5]
    out = capsys.readouterr().out
    assert "確かめ直します (1/3)" in out


def test_retry_gives_up(exp):
    sleeps = []
    site = check_pwa.UrlSite(SECRET_URL, FakeSiteSession(remote_routes(
        **{MODEL_PATH: FakeResponse(200, b"old-model")})))
    assert not check_pwa.check_with_retry(site, exp, attempts=3, interval=1, sleep=sleeps.append)
    assert sleeps == [1, 1]


# --- main ---


def test_main_remote_ok_and_url_not_printed(monkeypatch, capsys, exp_files):
    monkeypatch.setattr(check_pwa, "SW", exp_files["sw_path"])
    monkeypatch.setattr(check_pwa, "HEADERS_FILE", exp_files["headers_path"])
    monkeypatch.setenv("PWA_URL", SECRET_URL)
    code = check_pwa.main(["--manifest", str(exp_files["manifest_path"])],
                          session=FakeSiteSession(remote_routes()), sleep=lambda s: None)
    out = capsys.readouterr()
    assert code == 0
    assert "secret-subdomain" not in out.out + out.err


def test_main_remote_failure_url_not_printed(monkeypatch, capsys, exp_files):
    monkeypatch.setattr(check_pwa, "SW", exp_files["sw_path"])
    monkeypatch.setattr(check_pwa, "HEADERS_FILE", exp_files["headers_path"])
    monkeypatch.setenv("PWA_URL", SECRET_URL)
    err = requests.ConnectionError(f"HTTPSConnectionPool(host='{SECRET_URL[8:]}'): failed")
    code = check_pwa.main(["--manifest", str(exp_files["manifest_path"]), "--attempts", "2"],
                          session=FakeSiteSession({"vendor/model.json": err}),
                          sleep=lambda s: None)
    out = capsys.readouterr()
    assert code == 1
    assert "ConnectionError" in out.out
    assert "secret-subdomain" not in out.out + out.err


def test_main_dir(monkeypatch, tmp_path, exp_files):
    monkeypatch.setattr(check_pwa, "SW", exp_files["sw_path"])
    monkeypatch.setattr(check_pwa, "HEADERS_FILE", exp_files["headers_path"])
    site = make_dir(tmp_path / "site", site_files())
    assert check_pwa.main(["--dir", str(site), "--manifest",
                           str(exp_files["manifest_path"])]) == 0
    make_dir(site, {MODEL_PATH: b"other"})
    assert check_pwa.main(["--dir", str(site), "--manifest",
                           str(exp_files["manifest_path"])]) == 1


@pytest.mark.parametrize("value", [
    None, "", "http://secret-sub.example.com", "ftp://secret-sub", "secret-sub.workers.dev",
    "https://",
])
def test_main_rejects_missing_or_bad_url(monkeypatch, capsys, value):
    if value is None:
        monkeypatch.delenv("PWA_URL", raising=False)
    else:
        monkeypatch.setenv("PWA_URL", value)
    assert check_pwa.main([]) == 1
    out = capsys.readouterr()
    assert "環境変数 PWA_URL" in out.err
    assert "secret-sub" not in out.out + out.err


@pytest.mark.parametrize("url, ok", [
    ("https://poop-camera.example.workers.dev", True),
    ("http://127.0.0.1:8787", True),
    ("http://localhost:8787/", True),
    ("http://example.com", False),
    ("https://", False),
])
def test_valid_url(url, ok):
    assert check_pwa.valid_url(url) is ok


def test_repo_files_match():
    """リポジトリの一覧ファイル・sw.js・_headers が読める (手作業と Actions が使うもの)。"""
    exp = check_pwa.expected()
    assert exp.headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert exp.headers["Cross-Origin-Embedder-Policy"] == "require-corp"
