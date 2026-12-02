"""server.py (スマホモード) のテスト。検出器はスタブ、通知は記録するだけ。"""

import asyncio
import hashlib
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
from poopcam.model_update import ModelInfo, ModelUpdater
from poopcam.pipeline import DetectionPipeline
from poopcam.server import (
    PwaFiles,
    check_exposure,
    create_app,
    image_size,
    sanitize_camera_id,
)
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


def make_client(tmp_path, token=None, web_dir=None, max_upload_bytes=5_000_000, model=None):
    """model (ModelInfo) を渡すと、サーバーがそのモデルを使っていることにする (更新はしない)。"""
    settings = Settings(_env_file=None, server_api_token=token,
                        max_upload_bytes=max_upload_bytes)
    notifier = RecordingNotifier()
    pipeline = DetectionPipeline(StubDetector(), [notifier], ImageStorage(tmp_path / "cap"),
                                 cooldown_sec=600, min_consecutive_hits=1)
    updater = None
    if model is not None:
        updater = ModelUpdater(settings, build=lambda *_: StubDetector())
        updater.current = model
    return TestClient(create_app(settings, pipeline, web_dir, updater=updater)), notifier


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
    (web / "vendor" / "ort").mkdir(parents=True)
    (web / "index.html").write_text("<title>Poop Camera</title>")
    (web / "sw.js").write_text("// service worker")
    (web / "vendor" / "ort" / "ort.wasm.min.mjs").write_text("// ONNX Runtime Web")
    return web


@pytest.mark.parametrize("path", ["/", "/index.html", "/sw.js", "/vendor/ort/ort.wasm.min.mjs"])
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


# --- PWA のブラウザ内検出に、サーバーが今使っているモデルを配る (#40) ---

MODEL_BODY = b"server-model-bytes"
MODEL_SHA = hashlib.sha256(MODEL_BODY).hexdigest()
RELEASE_URL = "/vendor/models/poop-test-v2.onnx"
LOCAL_URL = f"/api/model/local-{MODEL_SHA[:16]}.onnx"


def model_file(tmp_path, body=MODEL_BODY):
    f = tmp_path / "server-model.onnx"
    f.write_bytes(body)
    return f


def release_model(tmp_path) -> ModelInfo:
    """一覧ファイルの版 (公開済み) を使っているサーバー。"""
    return ModelInfo("release", "poop-test", 2, "試験用 v2", MODEL_SHA, model_file(tmp_path),
                     ("Home", "Poop"))


def local_model(tmp_path) -> ModelInfo:
    """一覧ファイルにない手元のモデル (MODEL_PATH) を使っているサーバー。"""
    return ModelInfo("local", sha256=MODEL_SHA, file=model_file(tmp_path), names=("Home", "Poop"))


def test_release_model_is_served_without_token(tmp_path):
    client, _ = make_client(tmp_path, token="s3cret", web_dir=make_pwa(tmp_path),
                            model=release_model(tmp_path))
    r = client.get("/vendor/model.json")
    assert r.status_code == 200
    assert {k: r.headers.get(k) for k in EXPECTED_PWA_HEADERS} == EXPECTED_PWA_HEADERS
    # サーバーと同じモデル。対象のクラスは、サーバーの TARGET_CLASSES
    assert r.json() == {
        "names": ["Home", "Poop"], "target_classes": ["dog"], "source": "release",
        "name": "poop-test", "version": 2, "label": "試験用 v2", "sha256": MODEL_SHA,
        "url": "models/poop-test-v2.onnx",
    }
    model = client.get(RELEASE_URL)  # 公開した版なので、トークンは要らない
    assert model.status_code == 200
    assert hashlib.sha256(model.content).hexdigest() == MODEL_SHA
    assert model.headers["etag"] == f'"{MODEL_SHA}"'
    assert model.headers["cache-control"] == "no-cache"
    # 手元のモデルの場所では配らない
    assert client.get(f"/api/model/local-{MODEL_SHA[:16]}.onnx",
                      headers={"Authorization": "Bearer s3cret"}).status_code == 404


def test_local_model_needs_token(tmp_path):
    client, _ = make_client(tmp_path, token="s3cret", web_dir=make_pwa(tmp_path),
                            model=local_model(tmp_path))
    info = client.get("/vendor/model.json").json()
    # 手元のモデルは、名前・版・表示名・パスを出さない。場所は api/ の下 (トークンが要る)
    assert info == {
        "names": ["Home", "Poop"], "target_classes": ["dog"], "source": "local",
        "name": None, "version": None, "label": None, "sha256": MODEL_SHA,
        "url": f"../api/model/local-{MODEL_SHA[:16]}.onnx",
    }
    assert "server-model" not in json.dumps(info)
    assert client.get(LOCAL_URL).status_code == 401
    assert client.get(LOCAL_URL, headers={"Authorization": "Bearer wrong"}).status_code == 401
    r = client.get(LOCAL_URL, headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200
    assert hashlib.sha256(r.content).hexdigest() == MODEL_SHA
    assert r.headers["cache-control"] == "private, no-cache"  # 途中 (Cloudflare) に残さない
    # トークンなしで取れる場所 (vendor/models/) では配らない
    assert client.get(f"/vendor/models/local-{MODEL_SHA[:16]}.onnx").status_code == 404


def test_only_the_current_model_is_served(tmp_path):
    client, _ = make_client(tmp_path, web_dir=make_pwa(tmp_path), model=release_model(tmp_path))
    for path in ["/vendor/models/poop-test-v1.onnx", "/vendor/models/other-v2.onnx",
                 "/vendor/models/server-model.onnx"]:
        assert client.get(path).status_code == 404, path


def test_model_not_modified(tmp_path):
    client, _ = make_client(tmp_path, web_dir=make_pwa(tmp_path), model=release_model(tmp_path))
    r = client.get(RELEASE_URL, headers={"If-None-Match": f'"{MODEL_SHA}"'})
    assert r.status_code == 304
    assert r.content == b""


def test_model_replaced_on_disk_is_not_served(tmp_path):
    """読み込んだあとにファイルを置き換えたら、使っているモデルと違うので配らない。"""
    info = release_model(tmp_path)
    client, _ = make_client(tmp_path, web_dir=make_pwa(tmp_path), model=info)
    assert client.get(RELEASE_URL).status_code == 200
    info.file.write_bytes(b"replaced-model-bytes!")
    assert client.get(RELEASE_URL).status_code == 404


def test_model_json_needs_onnx_runtime_and_a_model(tmp_path):
    web = make_pwa(tmp_path)
    client, _ = make_client(tmp_path / "a", web_dir=web)  # 配るモデルがない
    assert client.get("/vendor/model.json").status_code == 404
    for f in (web / "vendor" / "ort").iterdir():
        f.unlink()
    (web / "vendor" / "ort").rmdir()
    # ONNX Runtime Web がない (prepare_web.py を実行していない)
    client, _ = make_client(tmp_path, web_dir=web, model=release_model(tmp_path))
    r = client.get("/vendor/model.json")
    assert r.status_code == 404
    assert "prepare_web.py" in r.json()["detail"]


def test_models_in_web_camera_vendor_are_not_served(tmp_path):
    """vendor/ に置いたモデル (prepare_web.py --model・以前の vendor/model.onnx) は配らない。"""
    web = make_pwa(tmp_path)
    (web / "vendor" / "models").mkdir()
    (web / "vendor" / "model.onnx").write_bytes(b"private")
    (web / "vendor" / "models" / "local-0123456789abcdef.onnx").write_bytes(b"private")
    (web / "vendor" / "notes.txt").write_text("private")
    client, _ = make_client(tmp_path, web_dir=web)
    assert client.get("/vendor/ort/ort.wasm.min.mjs").status_code == 200
    for path in ["/vendor/model.onnx", "/vendor/models/local-0123456789abcdef.onnx",
                 "/vendor/notes.txt", "/vendor/model.json"]:
        assert client.get(path).status_code == 404, path


@pytest.mark.parametrize("path", [
    "vendor/model.onnx", "vendor/ort/../model.onnx", "VENDOR/model.onnx", "vendor/./model.onnx",
    "vendor/ort/../../vendor/model.onnx",
])
def test_pwa_files_hide_vendor_whatever_the_path(tmp_path, path):
    """パスの書き方 (.. や、大文字と小文字の区別がないファイルシステム) によらず、隠す。"""
    web = make_pwa(tmp_path)
    (web / "vendor" / "model.onnx").write_bytes(b"private")
    files = PwaFiles(directory=web)
    assert files.lookup_path(path) == ("", None)
    full, st = files.lookup_path("vendor/ort/ort.wasm.min.mjs")
    assert st is not None and full.endswith("ort.wasm.min.mjs")
    assert files.lookup_path("index.html")[1] is not None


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
