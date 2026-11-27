"""server.py (スマホモード) のテスト。検出器はスタブ、通知は記録するだけ。"""

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from poop_detector.config import Settings
from poop_detector.detector import Detection
from poop_detector.pipeline import DetectionPipeline
from poop_detector.server import check_exposure, create_app, image_size, sanitize_camera_id
from poop_detector.storage import ImageStorage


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
