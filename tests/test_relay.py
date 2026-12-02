"""サーバーにつないだカメラの映像を配る (relay.FrameRelay、GET /api/frame・/api/cameras) のテスト。

本物の RTSP にはつながず、RtspCamera の capture_factory に偽の VideoCapture を渡す。
スレッドは動かさず (autostart=False)、step() でコマを 1 つずつ届ける。時計も偽物にする。
"""

import asyncio
import logging
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from poopcam.camera import FrameSnapshot, RtspCamera, mask_url
from poopcam.config import Settings
from poopcam.pipeline import DetectionPipeline
from poopcam.relay import FrameRelay, FrameUnavailable
from poopcam.server import build_relay, close_idle_camera, create_app
from poopcam.storage import ImageStorage

URL = "rtsp://user:s3cret@192.168.0.10:554/stream1"
TOKEN = "t0ken"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class FeedCapture:
    """偽の VideoCapture。feed() で入れたコマを read() で返す。"""

    def __init__(self):
        self.queue = []
        self.released = False

    def isOpened(self):  # noqa: N802 (cv2 の名前に合わせる)
        return True

    def read(self):
        return self.queue.pop(0) if self.queue else (False, None)

    def release(self):
        self.released = True


def image(seed: int) -> np.ndarray:
    """JPEG の画質で大きさが変わるよう、模様のある画像にする。"""
    return np.random.default_rng(seed).integers(0, 256, (48, 64, 3), dtype=np.uint8)


class Rig:
    """FrameRelay と、それが開いたカメラ・偽の VideoCapture を持つ。"""

    def __init__(self, clock=None, **kwargs):
        self.clock = clock or Clock()
        self.cameras: list[RtspCamera] = []
        self.captures: list[FeedCapture] = []
        self.relay = FrameRelay(self._open, name=mask_url(URL), clock=self.clock, **kwargs)

    def _open(self):
        cap = FeedCapture()
        self.captures.append(cap)
        cam = RtspCamera(URL, capture_factory=lambda _u: cap, clock=self.clock, autostart=False)
        self.cameras.append(cam)
        return cam

    def deliver(self, seed: int) -> None:
        """いま開いているカメラに、新しいコマを 1 つ届ける。"""
        self.captures[-1].queue.append((True, image(seed)))
        assert self.cameras[-1].step()


def make_client(rig: Rig | None, token: str | None = TOKEN) -> TestClient:
    class NoDetector:
        target_classes = {"Poop"}

        def detect(self, frame):
            return []

    settings = Settings(_env_file=None, server_api_token=token)
    # 検出しないので、画像は保存しない (保存先のフォルダも作られない)
    pipeline = DetectionPipeline(NoDetector(), [], ImageStorage(Path("unused")), 600, 1)
    return TestClient(create_app(settings, pipeline, relay=rig.relay if rig else None))


# ---- GET /api/frame ----

def test_frame_and_cameras_require_a_token_and_do_not_open_the_camera():
    rig = Rig()
    client = make_client(rig)
    for path in ("/api/frame", "/api/cameras"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get(f"/api/frame?token={TOKEN}").status_code == 401  # URL のトークンは使わない
    assert rig.cameras == []                     # トークンのない要求では、カメラを読み始めない


def test_frame_is_503_until_the_first_frame_arrives():
    rig = Rig()
    client = make_client(rig)
    r = client.get("/api/frame", headers=AUTH)
    assert r.status_code == 503
    assert r.json()["reason"] == "starting" and r.json()["detail"]
    assert r.headers["cache-control"] == "no-store"
    assert len(rig.cameras) == 1 and rig.relay.is_open   # 最初の要求で、カメラを読み始める


def test_frame_is_503_when_the_frame_is_too_old():
    rig = Rig(stale_after_sec=15)
    client = make_client(rig)
    client.get("/api/frame", headers=AUTH)
    rig.deliver(1)
    rig.clock.t += 15
    assert client.get("/api/frame", headers=AUTH).status_code == 200
    rig.clock.t += 1                             # 届いてから 16 秒 (カメラから届かなくなった)
    r = client.get("/api/frame", headers=AUTH)
    assert r.status_code == 503 and r.json()["reason"] == "stale"


def test_same_frame_same_seq_and_jpeg_new_frame_new_seq():
    rig = Rig()
    client = make_client(rig)
    client.get("/api/frame", headers=AUTH)
    rig.deliver(1)

    first = client.get("/api/frame", headers=AUTH)
    assert first.status_code == 200
    assert first.headers["content-type"] == "image/jpeg"
    assert first.headers["cache-control"] == "no-store"
    assert first.headers["x-frame-seq"] == "1"
    assert first.headers["x-frame-age"] == "0.00"
    decoded = cv2.imdecode(np.frombuffer(first.content, np.uint8), cv2.IMREAD_COLOR)
    assert decoded.shape == (48, 64, 3)

    rig.clock.t += 2.5
    again = client.get("/api/frame", headers=AUTH)
    assert again.headers["x-frame-seq"] == "1"   # 新しいコマが来ていなければ、同じ番号
    assert again.content == first.content        # 同じ JPEG
    assert again.headers["x-frame-age"] == "2.50"

    rig.deliver(2)
    rig.deliver(3)                               # 間のコマは配らない (最新だけ)
    newer = client.get("/api/frame", headers=AUTH)
    assert newer.headers["x-frame-seq"] == "2"   # 番号は配ったコマごとに 1 つ増える
    assert newer.content != first.content


def test_jpeg_is_made_once_per_frame(monkeypatch):
    calls = []
    original = cv2.imencode

    def counting(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr("poopcam.relay.cv2.imencode", counting)
    rig = Rig()
    client = make_client(rig)
    client.get("/api/frame", headers=AUTH)
    rig.deliver(1)
    for _ in range(5):                           # 見ている端末が何台でも
        assert client.get("/api/frame", headers=AUTH).status_code == 200
    assert len(calls) == 1
    rig.deliver(2)
    client.get("/api/frame", headers=AUTH)
    client.get("/api/frame", headers=AUTH)
    assert len(calls) == 2


def test_frame_is_404_without_a_camera():
    client = make_client(None)
    r = client.get("/api/frame", headers=AUTH)
    assert r.status_code == 404


# ---- 見ている人がいる間だけ読む ----

def test_closes_the_camera_when_nobody_watches_and_reopens_on_request():
    rig = Rig(idle_close_sec=90)
    client = make_client(rig)
    client.get("/api/frame", headers=AUTH)
    rig.deliver(1)
    assert client.get("/api/frame", headers=AUTH).headers["x-frame-seq"] == "1"

    rig.clock.t += 89
    assert rig.relay.close_if_idle() is False    # まだ閉じない
    assert not rig.captures[0].released
    rig.clock.t += 1
    assert rig.relay.close_if_idle() is True     # 90 秒要求がなかったので閉じる
    assert rig.captures[0].released and not rig.relay.is_open
    assert rig.relay.close_if_idle() is False    # 閉じたものは閉じない

    r = client.get("/api/frame", headers=AUTH)   # また見に来たら
    assert r.status_code == 503 and r.json()["reason"] == "starting"
    assert len(rig.cameras) == 2                 # つなぎ直す
    rig.deliver(1)                               # つなぎ直したカメラの 1 コマ目
    r = client.get("/api/frame", headers=AUTH)
    assert r.headers["x-frame-seq"] == "2"       # 番号は戻らない (PWA が同じコマと見なさない)


def test_requests_keep_the_camera_open():
    rig = Rig(idle_close_sec=90)
    client = make_client(rig)
    client.get("/api/frame", headers=AUTH)
    for _ in range(5):
        rig.clock.t += 60                        # PWA の間隔の最大 (60 秒) で見続ける
        client.get("/api/frame", headers=AUTH)
        assert rig.relay.close_if_idle() is False
    assert len(rig.cameras) == 1


def test_background_task_closes_the_idle_camera():
    rig = Rig(idle_close_sec=90)
    client = make_client(rig)
    client.get("/api/frame", headers=AUTH)
    rig.deliver(1)                               # カメラにつながった
    rig.clock.t += 91

    async def run():
        task = asyncio.create_task(close_idle_camera(rig.relay, every_sec=0.01))
        for _ in range(200):
            if not rig.relay.is_open:
                break
            await asyncio.sleep(0.01)
        task.cancel()

    asyncio.run(run())
    assert not rig.relay.is_open and rig.captures[0].released


def test_shutdown_closes_the_camera():
    rig = Rig()
    with make_client(rig) as client:             # lifespan を動かす
        client.get("/api/frame", headers=AUTH)
        rig.deliver(1)
        assert rig.relay.is_open
    assert not rig.relay.is_open and rig.captures[0].released


class StubCamera:
    """peek() の結果を、テストが決める偽のカメラ。"""

    def __init__(self):
        self.snap = None

    def peek(self):
        return self.snap

    def close(self):
        pass


def test_an_older_frame_never_gets_a_newer_seq():
    # 同時に来た要求の片方が、先に新しいコマを JPEG にしていたら、古いコマで番号を進めない
    clock = Clock()
    cam = StubCamera()
    relay = FrameRelay(lambda: cam, clock=clock)
    cam.snap = FrameSnapshot(image(2), 2, clock.t)
    newer = relay.frame()
    cam.snap = FrameSnapshot(image(1), 1, clock.t)  # 先に peek() していた、古いコマ
    older = relay.frame()
    assert (older.seq, older.jpeg) == (newer.seq, newer.jpeg)


def test_jpeg_quality_changes_the_size():
    sizes = {}
    for quality in (30, 95):
        clock = Clock()
        cam = StubCamera()
        cam.snap = FrameSnapshot(image(1), 1, clock.t)
        sizes[quality] = len(FrameRelay(lambda c=cam: c, jpeg_quality=quality,
                                        clock=clock).frame().jpeg)
    assert sizes[30] < sizes[95]


def test_unavailable_has_a_reason():
    relay = FrameRelay(StubCamera, clock=Clock())
    with pytest.raises(FrameUnavailable) as e:
        relay.frame()
    assert e.value.reason == "starting"


# ---- GET /api/cameras・/api/health ----

def test_cameras_lists_the_server_camera_only_when_configured():
    assert make_client(Rig()).get("/api/cameras", headers=AUTH).json() == {"cameras": [
        {"id": "server", "label": "サーバーにつないだカメラ", "frame_path": "api/frame"},
    ]}
    assert make_client(None).get("/api/cameras", headers=AUTH).json() == {"cameras": []}


def test_health_does_not_tell_whether_there_is_a_camera():
    # トークンなしで見えるので、家にカメラがあることを外に知らせない
    with_camera = make_client(Rig()).get("/api/health").json()
    without = make_client(None).get("/api/health").json()
    assert with_camera == without


def test_cameras_does_not_open_the_camera():
    rig = Rig()
    make_client(rig).get("/api/cameras", headers=AUTH)
    assert rig.cameras == []


# ---- 設定から作る ----

def test_build_relay_needs_rtsp_url():
    assert build_relay(Settings(_env_file=None)) is None
    relay = build_relay(Settings(_env_file=None, rtsp_url=URL, frame_jpeg_quality=60))
    assert relay is not None and relay.name == "rtsp://192.168.0.10:554"   # パスワードを出さない
    assert relay._quality == 60
    assert not relay.is_open                     # 起動しただけでは、カメラを読まない


def test_build_relay_with_a_missing_video_stops(tmp_path):
    with pytest.raises(SystemExit):
        build_relay(Settings(_env_file=None), str(tmp_path / "none.mp4"))


@pytest.mark.parametrize("quality", [0, 101])
def test_frame_jpeg_quality_must_be_1_to_100(quality):
    with pytest.raises(ValueError):
        Settings(_env_file=None, frame_jpeg_quality=quality)


def test_logs_never_contain_the_password(caplog):
    caplog.set_level(logging.DEBUG)
    rig = Rig(idle_close_sec=1)
    client = make_client(rig)
    client.get("/api/frame", headers=AUTH)
    rig.deliver(1)
    client.get("/api/frame", headers=AUTH)
    rig.clock.t += 2
    rig.relay.close_if_idle()
    assert "カメラを読み始めます" in caplog.text and "カメラを閉じます" in caplog.text
    assert "192.168.0.10" in caplog.text
    assert "s3cret" not in caplog.text
