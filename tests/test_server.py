"""server.py (スマホモード) のテスト。検出器はスタブ、通知は記録するだけ。"""

import asyncio
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from poopcam.config import Settings
from poopcam.detector import Detection
from poopcam.pipeline import DetectionPipeline
from poopcam.server import check_exposure, create_app, image_size, sanitize_camera_id
from poopcam.storage import ImageStorage

WEB_CAMERA_DIR = Path(__file__).resolve().parents[1] / "web-camera"


class StubDetector:
    target_classes = {"dog"}

    def detect(self, frame):
        return [Detection("dog", 0.91, (10, 20, 110, 220))]


class RecordingNotifier:
    name = "rec"

    def __init__(self):
        self.sent = []

    def send(self, n):
        self.sent.append(n)


def jpeg(w=320, h=240) -> bytes:
    ok, buf = cv2.imencode(".jpg", np.zeros((h, w, 3), dtype=np.uint8))
    assert ok
    return buf.tobytes()


def make_client(tmp_path, token=None, web_dir=None, max_upload_bytes=5_000_000):
    settings = Settings(_env_file=None, server_api_token=token,
                        max_upload_bytes=max_upload_bytes)
    notifier = RecordingNotifier()
    pipeline = DetectionPipeline(StubDetector(), [notifier], ImageStorage(tmp_path / "cap"),
                                 cooldown_sec=600, min_consecutive_hits=1)
    return TestClient(create_app(settings, pipeline, web_dir)), notifier


def test_health(tmp_path):
    client, _ = make_client(tmp_path)
    assert client.get("/api/health").json() == {
        "status": "ok", "target_classes": ["dog"], "auth_required": False,
        # 一覧ファイルの版でないモデル (MODEL_PATH) は、名前・版・表示名を出さない
        "model": {"source": "local", "name": None, "version": None, "label": None},
    }


def test_post_detect_returns_result_and_notifies_once(tmp_path):
    client, notifier = make_client(tmp_path)
    files = {"image": ("f.jpg", jpeg(), "image/jpeg")}

    r = client.post("/api/detect", files=files, data={"camera_id": "garden"})
    assert r.status_code == 200
    body = r.json()
    assert body["width"] == 320 and body["height"] == 240
    assert body["detections"] == [{"label": "dog", "confidence": 0.91, "box": [10, 20, 110, 220]}]
    assert body["notified"] == ["dog"]

    # クールダウン中は通知しない
    r2 = client.post("/api/detect", files=files, data={"camera_id": "garden"})
    assert r2.json()["notified"] == []
    assert len(notifier.sent) == 1
    assert "[garden]" in notifier.sent[0].message


def test_post_detect_notify_false_only_detects(tmp_path):
    """デモの画像アップロード (notify=false) は通知もクールダウンの消費もしない。"""
    client, notifier = make_client(tmp_path)
    files = {"image": ("f.jpg", jpeg(), "image/jpeg")}
    r = client.post("/api/detect", files=files, data={"camera_id": "garden", "notify": "false"})
    assert r.json()["detections"] and r.json()["notified"] == []
    assert notifier.sent == []
    # 後から来たカメラのフレームは普通に通知される
    r2 = client.post("/api/detect", files=files, data={"camera_id": "garden"})
    assert r2.json()["notified"] == ["dog"]


def test_post_detect_rejects_bad_image(tmp_path):
    client, _ = make_client(tmp_path)
    r = client.post("/api/detect", files={"image": ("x.jpg", b"not an image", "image/jpeg")})
    assert r.status_code == 400


def test_post_detect_rejects_too_large(tmp_path):
    client, _ = make_client(tmp_path, max_upload_bytes=100)
    r = client.post("/api/detect", files={"image": ("f.jpg", jpeg(), "image/jpeg")})
    assert r.status_code == 413


def test_post_detect_requires_token(tmp_path):
    client, _ = make_client(tmp_path, token="s3cret")
    files = {"image": ("f.jpg", jpeg(), "image/jpeg")}
    assert client.post("/api/detect", files=files).status_code == 401
    assert client.post("/api/detect", files=files,
                       headers={"Authorization": "Bearer wrong"}).status_code == 401
    ok = client.post("/api/detect", files=files, headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 200


def multipart_body(image: bytes, boundary: str = "testboundary") -> bytes:
    return (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="image"; filename="f.jpg"\r\n'
        "Content-Type: image/jpeg\r\n\r\n"
    ).encode() + image + f"\r\n--{boundary}--\r\n".encode()


MULTIPART_HEADERS = {"Content-Type": "multipart/form-data; boundary=testboundary"}


class TrackedBody:
    """本文を 64KB ずつ送り、どこまで読まれたかを記録する (Content-Length なし = chunked)。"""

    def __init__(self, data: bytes, chunk: int = 64 * 1024):
        self.data, self.chunk, self.sent = data, chunk, 0

    def __iter__(self):
        for i in range(0, len(self.data), self.chunk):
            part = self.data[i:i + self.chunk]
            self.sent += len(part)
            yield part


def test_unauthorized_upload_is_rejected_before_reading_body(tmp_path):
    """トークンがなければ、本文 (multipart) を読む前に 401 を返す。"""
    client, notifier = make_client(tmp_path, token="s3cret")
    body = TrackedBody(multipart_body(b"x" * 1_000_000))
    r = client.post("/api/detect", content=body, headers=MULTIPART_HEADERS)
    assert r.status_code == 401
    assert body.sent == 0
    assert notifier.sent == []


def post_in_chunks(app, data: bytes, chunk: int = 64 * 1024,
                   content_length: bool = False) -> tuple[int, int]:
    """ASGI アプリに本文を少しずつ渡して POST する (既定は Content-Length なし)。

    TestClient は最初の receive() で本文を全部渡すので、途中で打ち切るかはこれで確かめる。
    戻り値は (ステータス, アプリが受け取ったバイト数)。
    """
    pos = 0
    messages = []

    async def receive():
        nonlocal pos
        part = data[pos:pos + chunk]
        pos += len(part)
        return {"type": "http.request", "body": part, "more_body": pos < len(data)}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": "/api/detect", "raw_path": b"/api/detect", "root_path": "",
        "query_string": b"", "client": ("test", 1), "server": ("test", 80),
        "headers": [(b"content-type", MULTIPART_HEADERS["Content-Type"].encode())],
    }
    if content_length:
        scope["headers"].append((b"content-length", str(len(data)).encode()))
    asyncio.run(app(scope, receive, send))
    status = next(m["status"] for m in messages if m["type"] == "http.response.start")
    return status, pos


def test_large_content_length_is_rejected_before_reading_body(tmp_path):
    client, notifier = make_client(tmp_path, max_upload_bytes=1000)
    status, received = post_in_chunks(client.app, multipart_body(b"x" * 200_000),
                                      content_length=True)
    assert status == 413
    assert received == 0
    assert notifier.sent == []


def test_chunked_body_is_cut_off_at_limit(tmp_path):
    """Content-Length がない本文も、上限を超えた時点で読むのをやめて 413 を返す。"""
    client, notifier = make_client(tmp_path, max_upload_bytes=1000)
    status, received = post_in_chunks(client.app, multipart_body(b"x" * 1_000_000))
    assert status == 413
    assert received <= 1000 + 64 * 1024 + 64 * 1024  # 上限を 1 チャンク超えたところで止まる
    assert notifier.sent == []


def test_chunked_body_within_limit_is_accepted(tmp_path):
    client, notifier = make_client(tmp_path)
    status, _ = post_in_chunks(client.app, multipart_body(jpeg()), chunk=100)
    assert status == 200
    assert len(notifier.sent) == 1


def test_new_api_paths_require_token_by_default(tmp_path):
    """/api/ 以下は health 以外トークンが必要 (新しいエンドポイントの付け忘れを防ぐ)。"""
    client, _ = make_client(tmp_path, token="s3cret")
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/anything").status_code == 401
    auth = {"Authorization": "Bearer s3cret"}
    assert client.get("/api/anything", headers=auth).status_code == 404


def test_websocket_stream(tmp_path):
    client, notifier = make_client(tmp_path)
    with client.websocket_connect("/ws/detect?camera_id=balcony") as ws:
        ws.send_json({"token": ""})
        assert ws.receive_json() == {"ready": True, "camera_id": "balcony"}
        ws.send_bytes(jpeg())
        first = ws.receive_json()
        ws.send_bytes(jpeg())
        second = ws.receive_json()
        ws.send_bytes(b"garbage")
        err = ws.receive_json()
    assert first["notified"] == ["dog"] and first["detections"][0]["label"] == "dog"
    assert second["notified"] == []
    assert "error" in err
    assert len(notifier.sent) == 1


@pytest.mark.parametrize("first_message", [
    {"token": "wrong"},
    {"token": ""},
    {},
    ["s3cret"],
])
def test_websocket_rejects_bad_auth(tmp_path, first_message):
    client, _ = make_client(tmp_path, token="s3cret")
    with pytest.raises(WebSocketDisconnect) as e, \
            client.websocket_connect("/ws/detect") as ws:
        ws.send_json(first_message)
        ws.receive_json()
    assert e.value.code == 1008


def test_websocket_rejects_binary_before_auth(tmp_path):
    client, _ = make_client(tmp_path)
    with pytest.raises(WebSocketDisconnect) as e, \
            client.websocket_connect("/ws/detect") as ws:
        ws.send_bytes(jpeg())
        ws.receive_json()
    assert e.value.code == 1008


def test_websocket_token_in_first_message(tmp_path):
    client, _ = make_client(tmp_path, token="s3cret")
    with client.websocket_connect("/ws/detect") as ws:
        ws.send_json({"token": "s3cret"})
        assert ws.receive_json()["ready"] is True
        ws.send_bytes(jpeg())
        assert ws.receive_json()["detections"]


def test_websocket_ignores_token_in_query(tmp_path):
    """URL のトークンは受け付けない (ログに残るため)。"""
    client, _ = make_client(tmp_path, token="s3cret")
    with pytest.raises(WebSocketDisconnect), \
            client.websocket_connect("/ws/detect?token=s3cret") as ws:
        ws.send_json({})
        ws.receive_json()


def png_header(w, h) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + w.to_bytes(4, "big") + \
        h.to_bytes(4, "big") + b"\x08\x02\x00\x00\x00"


def test_image_size_reads_headers():
    assert image_size(jpeg(320, 240)) == (320, 240)
    ok, buf = cv2.imencode(".png", np.zeros((30, 40, 3), dtype=np.uint8))
    assert image_size(buf.tobytes()) == (40, 30)
    assert image_size(b"GIF89a....") is None
    assert image_size(b"\xff\xd8\xff") is None  # 壊れた JPEG


def test_rejects_decompression_bomb(tmp_path):
    """ファイルは小さくても解像度が巨大な画像はデコード前に拒否する。"""
    client, _ = make_client(tmp_path)
    bomb = png_header(50000, 50000)
    r = client.post("/api/detect", files={"image": ("b.png", bomb, "image/png")})
    assert r.status_code == 400
    assert "解像度" in r.json()["detail"]


def test_serves_pwa(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<title>Poop Camera</title>")
    client, _ = make_client(tmp_path, web_dir=web)
    assert "Poop Camera" in client.get("/").text
    assert client.get("/api/health").status_code == 200  # API がマウントに食われない


# Cloudflare の公開版 (docs/deploy-cloudflare.md の _headers) と同じ値
EXPECTED_PWA_HEADERS = {
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-embedder-policy": "require-corp",
    "cache-control": "no-cache",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
}


def make_pwa(tmp_path):
    web = tmp_path / "web"
    (web / "vendor").mkdir(parents=True)
    (web / "index.html").write_text("<title>Poop Camera</title>")
    (web / "sw.js").write_text("// service worker")
    (web / "vendor" / "model.json").write_text("{}")
    return web


@pytest.mark.parametrize("path", ["/", "/index.html", "/sw.js", "/vendor/model.json"])
def test_pwa_has_cross_origin_isolation_headers(tmp_path, path):
    """PWA の静的ファイルに COOP / COEP と Cache-Control を付ける (crossOriginIsolated にする)。"""
    client, _ = make_client(tmp_path, web_dir=make_pwa(tmp_path))
    r = client.get(path)
    assert r.status_code == 200
    assert {k: r.headers.get(k) for k in EXPECTED_PWA_HEADERS} == EXPECTED_PWA_HEADERS


def test_pwa_headers_on_not_modified(tmp_path):
    """Cache-Control: no-cache で確かめに来たとき (304) も、同じヘッダーを返す。"""
    client, _ = make_client(tmp_path, web_dir=make_pwa(tmp_path))
    etag = client.get("/sw.js").headers["etag"]
    r = client.get("/sw.js", headers={"If-None-Match": etag})
    assert r.status_code == 304
    assert {k: r.headers.get(k) for k in EXPECTED_PWA_HEADERS} == EXPECTED_PWA_HEADERS


def test_api_has_no_pwa_headers(tmp_path):
    """API の応答には付けない (キャッシュの扱いは API ごとに決める)。"""
    client, _ = make_client(tmp_path, web_dir=make_pwa(tmp_path))
    r = client.get("/api/health")
    assert r.status_code == 200
    assert not set(EXPECTED_PWA_HEADERS) & set(r.headers)


class LoadedResources(HTMLParser):
    """HTML が読み込むリソース (script・link・img などの src / href) を集める。

    <a> はリンク先へ移るだけで読み込まないので除く。
    """

    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            self.urls += [v for k, v in attrs if k in ("src", "href", "srcset", "poster") and v]


EXTERNAL_URL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:)?//", re.IGNORECASE)
# JS / CSS の中で、外部の URL を読み込む書き方 (import・fetch・Worker・url())
EXTERNAL_LOAD = re.compile(
    r"""(?:\bimport\s*\(?|\bfrom|\bfetch\s*\(|\bWorker\s*\(|\bimportScripts\s*\(|\burl\()"""
    r"""\s*["'`]?(?:[a-z][a-z0-9+.-]*:)?//""",
    re.IGNORECASE,
)


def test_pwa_loads_no_external_resources():
    """PWA は外部のリソースを読まない。読むと、COEP (require-corp) で読み込めなくなる。"""
    parser = LoadedResources()
    parser.feed((WEB_CAMERA_DIR / "index.html").read_text(encoding="utf-8"))
    assert "app.js" in parser.urls  # 集められていること
    assert [u for u in parser.urls if EXTERNAL_URL.match(u)] == []

    manifest = json.loads((WEB_CAMERA_DIR / "manifest.webmanifest").read_text(encoding="utf-8"))
    icons = [icon["src"] for icon in manifest["icons"]]
    assert [u for u in icons if EXTERNAL_URL.match(u)] == []

    sources = [*WEB_CAMERA_DIR.glob("*.js"), *WEB_CAMERA_DIR.glob("*.css")]
    assert sources
    for f in sources:
        assert EXTERNAL_LOAD.search(f.read_text(encoding="utf-8")) is None, f.name


@pytest.mark.parametrize(("host", "token", "ok"), [
    ("127.0.0.1", None, True),
    ("localhost", None, True),
    ("::1", None, True),
    ("0.0.0.0", None, False),
    ("192.168.1.10", None, False),
    ("0.0.0.0", "s3cret", True),
])
def test_check_exposure(host, token, ok):
    settings = Settings(_env_file=None, server_api_token=token)
    if ok:
        check_exposure(host, settings)
    else:
        with pytest.raises(SystemExit, match="SERVER_API_TOKEN"):
            check_exposure(host, settings)


def test_empty_token_env_means_unset(monkeypatch):
    """`SERVER_API_TOKEN=` (空) は未設定扱い。空のまま外部公開できない。"""
    monkeypatch.setenv("SERVER_API_TOKEN", "")
    settings = Settings(_env_file=None)
    assert settings.server_api_token is None
    with pytest.raises(SystemExit):
        check_exposure("0.0.0.0", settings)


def test_empty_bearer_is_rejected(tmp_path):
    client, _ = make_client(tmp_path, token="s3cret")
    r = client.post("/api/detect", files={"image": ("f.jpg", jpeg(), "image/jpeg")},
                    headers={"Authorization": "Bearer "})
    assert r.status_code == 401


@pytest.mark.parametrize(("raw", "expected"), [
    ("garden", "garden"), ("../../etc", "etc"), ("", "phone"), ("庭 cam!", "庭cam"),
])
def test_sanitize_camera_id(raw, expected):
    assert sanitize_camera_id(raw) == expected
