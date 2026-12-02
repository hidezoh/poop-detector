"""RtspCamera のテスト。実際のカメラには接続せず、偽の VideoCapture で確かめる。"""

import logging
import threading
import time

import numpy as np
import pytest

from poopcam.camera import RtspCamera, mask_url, open_camera
from poopcam.config import Settings

URL = "rtsp://user:s3cret@192.168.0.10:554/stream1"


class FakeCapture:
    """read() の結果を順に返す偽の VideoCapture。尽きたら失敗を返す。"""

    def __init__(self, reads, opened=True):
        self.reads = list(reads)
        self.opened = opened
        self.released = False

    def isOpened(self):  # noqa: N802 (cv2 の名前に合わせる)
        return self.opened

    def read(self):
        return self.reads.pop(0) if self.reads else (False, None)

    def release(self):
        self.released = True


def frame(value: int) -> np.ndarray:
    return np.full((4, 6, 3), value, dtype=np.uint8)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make(captures, clock=None, **kwargs):
    queue = list(captures)
    created = []

    def factory(url):
        cap = queue.pop(0)
        created.append((url, cap))
        return cap

    # スレッドを動かさないテストでは、新しいコマを待たない (待っても誰も届けない)
    kwargs.setdefault("frame_wait_sec", 0)
    kwargs.setdefault("first_frame_wait_sec", 0)
    cam = RtspCamera(URL, capture_factory=factory, clock=clock or Clock(), autostart=False,
                     **kwargs)
    return cam, created


def test_read_is_none_before_the_first_frame():
    cam, _ = make([FakeCapture([])])
    assert cam.read() is None


def test_read_returns_the_latest_frame_as_a_copy():
    shared = frame(2)
    cam, created = make([FakeCapture([(True, frame(1)), (True, shared), (True, shared)])])
    assert cam.step() and cam.step()
    got = cam.read()
    assert got is not None and int(got[0, 0, 0]) == 2   # 古い 1 コマ目ではなく最新
    got[:] = 99                                          # 呼び出し側が書き換えても
    assert cam.step()
    assert int(cam.read()[0, 0, 0]) == 2                 # カメラの持つコマは変わらない
    assert created[0][0] == URL


def test_the_same_frame_is_never_returned_twice():
    # 映像が止まったとき、同じ 1 コマを何度も検出して「続けて検出」と数えないため
    cam, _ = make([FakeCapture([(True, frame(1)), (True, frame(2))])])
    cam.step()
    assert cam.read() is not None
    assert cam.read() is None                            # 新しいコマが来ていない
    assert cam.read() is None
    cam.step()
    assert int(cam.read()[0, 0, 0]) == 2                 # 新しいコマが来たら返す


def test_stale_frame_is_dropped():
    clock = Clock()
    cam, _ = make([FakeCapture([(True, frame(1))])], clock=clock, stale_after_sec=10)
    cam.step()
    clock.t = 9
    assert cam.read() is not None                        # 届いて 9 秒なら返す

    clock = Clock()
    cam, _ = make([FakeCapture([(True, frame(1))])], clock=clock, stale_after_sec=10)
    cam.step()
    clock.t = 11                                          # 届いて 10 秒を超えたコマは返さない
    assert cam.read() is None


def test_reconnects_after_a_failed_read():
    first = FakeCapture([(True, frame(1))])               # 2 回目の read で失敗する
    second = FakeCapture([(True, frame(3))])
    cam, created = make([first, second])
    assert cam.step() is True
    assert cam.step() is False                            # 失敗 → 解放してつなぎ直す準備
    assert first.released
    assert cam.step() is True                             # 新しい接続で読めた
    assert len(created) == 2
    assert int(cam.read()[0, 0, 0]) == 3


def test_failed_open_returns_false_and_releases():
    bad = FakeCapture([], opened=False)
    cam, _ = make([bad, FakeCapture([(True, frame(5))])])
    assert cam.step() is False
    assert bad.released
    assert cam.step() is True


def test_mask_url_keeps_only_scheme_and_host():
    assert mask_url(URL) == "rtsp://192.168.0.10:554"
    assert mask_url("rtsp://192.168.0.10/stream1") == "rtsp://192.168.0.10"
    assert mask_url("rtsp://192.168.0.10:554") == "rtsp://192.168.0.10:554"


@pytest.mark.parametrize("url", [
    "rtsp://user:p@ss@192.168.0.10:554/stream1",             # パスワードに @ (エンコード忘れ)
    "rtsp://user:pa/ss@192.168.0.10:554/stream1",            # パスワードに /
    "rtsp://user:pa?ss#x@192.168.0.10:554/stream1",          # パスワードに ? と #
    "rtsp://user:s3cret@192.168.0.10:554/live?token=tk3n",   # クエリに秘密
])
def test_mask_url_never_leaks_secrets(url):
    assert mask_url(url) == "rtsp://192.168.0.10:554"


def test_mask_url_does_not_echo_something_that_is_not_a_url():
    assert mask_url("user:s3cret@192.168.0.10") == "***"
    assert mask_url("") == "***"


def test_logs_never_contain_the_password(caplog):
    caplog.set_level(logging.DEBUG)
    cam, _ = make([FakeCapture([(True, frame(1))]), FakeCapture([], opened=False)])
    cam.step()
    cam.step()        # 読み取り失敗
    cam.step()        # 接続失敗
    assert caplog.records
    assert "s3cret" not in caplog.text


class EndlessCapture:
    """同じコマを返し続ける偽の VideoCapture。"""

    def isOpened(self):  # noqa: N802
        return True

    def read(self):
        time.sleep(0.005)
        return True, frame(7)

    def release(self):
        pass


def wait_for_frame(cam: RtspCamera, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while cam.read() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    return cam.read() is not None


def test_background_thread_reads_and_stops():
    cam = RtspCamera(URL, capture_factory=lambda _u: EndlessCapture())
    try:
        assert wait_for_frame(cam)
    finally:
        cam.close()
    assert not any(t.name == "rtsp-reader" and t.is_alive() for t in threading.enumerate())


def test_unexpected_error_keeps_the_reader_alive_and_does_not_log_the_url(caplog):
    caplog.set_level(logging.DEBUG)
    calls = []

    def factory(url):
        calls.append(url)
        if len(calls) == 1:
            raise RuntimeError(f"cannot open {url}")   # メッセージに、パスワード入りの URL が入る
        return EndlessCapture()

    cam = RtspCamera(URL, capture_factory=factory, reconnect_delay_sec=0.01)
    try:
        assert wait_for_frame(cam)                      # 1 回目の例外のあとも、つなぎ直して読めた
    finally:
        cam.close()
    assert len(calls) >= 2
    assert "RuntimeError" in caplog.text                # 型の名前は残す
    assert "s3cret" not in caplog.text and "cannot open" not in caplog.text


def test_open_camera_requires_rtsp_url():
    with pytest.raises(ValueError, match="RTSP_URL"):
        open_camera(Settings(_env_file=None, camera_backend="rtsp"))


def test_open_camera_builds_rtsp_camera(monkeypatch):
    created = {}

    class Spy:
        def __init__(self, url):
            created["url"] = url

    monkeypatch.setattr("poopcam.camera.RtspCamera", Spy)
    open_camera(Settings(_env_file=None, camera_backend="rtsp", rtsp_url=URL))
    assert created["url"] == URL


class SlowStartCapture(EndlessCapture):
    """最初のコマが届くまでに時間がかかる (接続した直後の) カメラ。"""

    def __init__(self, delay):
        self.delay, self.first = delay, True

    def read(self):
        if self.first:
            time.sleep(self.delay)
            self.first = False
        return super().read()


def test_the_first_read_waits_for_the_first_frame():
    # --once では、最初の read() がコマを待たないと、何も検出せずに終わってしまう (Codex の指摘)
    cam = RtspCamera(URL, capture_factory=lambda _u: SlowStartCapture(0.3),
                     first_frame_wait_sec=5)
    try:
        assert cam.read() is not None
    finally:
        cam.close()


def test_the_first_read_gives_up_after_the_wait():
    cam = RtspCamera(URL, capture_factory=lambda _u: SlowStartCapture(1.0),
                     first_frame_wait_sec=0.1)
    try:
        started = time.monotonic()
        assert cam.read() is None
        assert time.monotonic() - started < 0.8
    finally:
        cam.close()


def test_close_wakes_up_a_waiting_read():
    cam = RtspCamera(URL, capture_factory=lambda _u: FakeCapture([], opened=False),
                     first_frame_wait_sec=30, reconnect_delay_sec=0.05)
    result = {}
    reader = threading.Thread(target=lambda: result.setdefault("frame", cam.read()))
    reader.start()
    time.sleep(0.1)
    started = time.monotonic()
    cam.close()
    reader.join(timeout=2)
    assert not reader.is_alive() and result["frame"] is None
    assert time.monotonic() - started < 2


def test_peek_is_none_before_the_first_frame():
    cam, _ = make([FakeCapture([])])
    assert cam.peek() is None


def test_peek_does_not_consume_the_frame():
    # 配るとき (/api/frame) は、何人に配っても同じコマを返す。
    # read() の「同じコマを 2 度返さない」とは別
    cam, _ = make([FakeCapture([(True, frame(1)), (True, frame(2))])])
    cam.step()
    first = cam.peek()
    assert first is not None and first.seq == 1 and int(first.frame[0, 0, 0]) == 1
    assert cam.peek().seq == 1                           # 何度見ても同じコマ
    assert int(cam.read()[0, 0, 0]) == 1                 # 見ても、read() の分は残っている
    assert cam.peek().seq == 1                           # read() のあとも見られる
    cam.step()
    assert cam.peek().seq == 2 and int(cam.peek().frame[0, 0, 0]) == 2


def test_peek_returns_a_read_only_frame_with_the_capture_time():
    clock = Clock()
    cam, _ = make([FakeCapture([(True, frame(1))])], clock=clock)
    clock.t = 4.5
    cam.step()
    snap = cam.peek()
    assert snap.captured_at == 4.5
    with pytest.raises(ValueError):
        snap.frame[0, 0, 0] = 99                         # コピーしない代わりに、書き換えさせない
    got = cam.read()
    got[:] = 99                                          # read() が返すのはコピーで、書き換えられる
    assert int(cam.peek().frame[0, 0, 0]) == 1


class BlockingCapture(EndlessCapture):
    """read() が、release_read が set されるまで返らないカメラ (応答しなくなった RTSP)。"""

    def __init__(self):
        self.reading = threading.Event()
        self.release_read = threading.Event()
        self.released = False

    def read(self):
        self.reading.set()
        self.release_read.wait(5)
        return True, frame(7)

    def release(self):
        self.released = True


def test_close_releases_the_capture_even_when_a_read_is_stuck():
    # 待ちきれずに close() が戻っても、読み終わったところでスレッドが接続を閉じる。
    # サーバーはカメラを閉じて開き直すので、残すとカメラへの接続が増えていく
    cap = BlockingCapture()
    cam = RtspCamera(URL, capture_factory=lambda _u: cap)
    assert cap.reading.wait(2)
    cam.close(timeout=0.05)
    assert not cap.released                              # まだ cap.read() の中
    cap.release_read.set()
    deadline = time.monotonic() + 2
    while not cap.released and time.monotonic() < deadline:
        time.sleep(0.01)
    assert cap.released
