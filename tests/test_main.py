"""main.py の通知判定 (連続検出・クールダウン) とループのテスト。"""

import threading

import numpy as np
import pytest

from poopcam.config import Settings
from poopcam.detector import Detection
from poopcam.main import run
from poopcam.pipeline import DetectionPipeline, NotificationGate, format_notification
from poopcam.storage import ImageStorage


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_gate_requires_consecutive_hits():
    gate = NotificationGate(cooldown_sec=60, min_consecutive_hits=3, clock=Clock())
    assert gate.update({"dog"}) == set()
    assert gate.update({"dog"}) == set()
    assert gate.update(set()) == set()      # 途切れてリセット
    assert gate.update({"dog"}) == set()
    assert gate.update({"dog"}) == set()
    assert gate.update({"dog"}) == {"dog"}


def test_gate_cooldown():
    clock = Clock()
    gate = NotificationGate(cooldown_sec=60, min_consecutive_hits=1, clock=clock)
    assert gate.update({"dog"}) == {"dog"}
    clock.t = 30
    assert gate.update({"dog"}) == set()    # クールダウン中
    clock.t = 61
    assert gate.update({"dog"}) == {"dog"}


def test_gate_is_per_label():
    gate = NotificationGate(cooldown_sec=60, min_consecutive_hits=1, clock=Clock())
    assert gate.update({"dog"}) == {"dog"}
    assert gate.update({"dog", "poop"}) == {"poop"}


class StubCamera:
    def read(self):
        return np.zeros((480, 640, 3), dtype=np.uint8)

    def close(self):
        pass


class StubDetector:
    target_classes = {"dog"}

    def detect(self, frame):
        return [Detection("dog", 0.9, (10, 10, 100, 100))]


class RecordingNotifier:
    name = "rec"

    def __init__(self):
        self.sent = []

    def send(self, n):
        self.sent.append(n)


def test_run_once_saves_and_notifies(tmp_path):
    notifier = RecordingNotifier()
    run(Settings(_env_file=None), StubCamera(), StubDetector(), [notifier],
        ImageStorage(tmp_path), threading.Event(), once=True)
    assert len(notifier.sent) == 1
    n = notifier.sent[0]
    assert "dog" in n.message
    assert n.image_path.exists()


def test_notification_shows_poop_as_emoji_and_other_labels_as_is():
    dets = [Detection("Poop", 0.81, (0, 0, 10, 10)), Detection("dog", 0.9, (0, 0, 10, 10)),
            Detection("Home", 0.7, (0, 0, 10, 10))]
    n = format_notification(dets, {"Poop", "dog"}, source="garden")
    assert n.message.endswith("[garden] に検出: 💩 (81%), dog (90%)")  # 対象外の Home は出さない


def test_run_dry_run_does_not_notify(tmp_path):
    notifier = RecordingNotifier()
    run(Settings(_env_file=None), StubCamera(), StubDetector(), [notifier],
        ImageStorage(tmp_path), threading.Event(), once=True, dry_run=True)
    assert notifier.sent == []


def test_pipeline_cooldown_is_per_source(tmp_path):
    notifier = RecordingNotifier()
    pipeline = DetectionPipeline(StubDetector(), [notifier], ImageStorage(tmp_path),
                                 cooldown_sec=600, min_consecutive_hits=1)
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    assert pipeline.process(frame, "garden").notified == {"dog"}
    assert pipeline.process(frame, "garden").notified == set()   # クールダウン中
    assert pipeline.process(frame, "balcony").notified == {"dog"}  # 別カメラは別扱い
    assert "[balcony]" in notifier.sent[-1].message


def test_pipeline_global_rate_limit_across_sources(tmp_path):
    """camera_id を変えてもクールダウンをすり抜けて連投できない。"""
    clock = Clock()
    notifier = RecordingNotifier()
    pipeline = DetectionPipeline(StubDetector(), [notifier], ImageStorage(tmp_path),
                                 cooldown_sec=600, min_consecutive_hits=1, clock=clock,
                                 notify_min_interval_sec=60)
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    assert pipeline.process(frame, "a").notified == {"dog"}
    assert pipeline.process(frame, "b").notified == set()  # 全体の間隔内
    clock.t = 61
    assert pipeline.process(frame, "c").notified == {"dog"}
    assert len(notifier.sent) == 2


def test_rate_limited_source_is_not_put_on_cooldown(tmp_path):
    """全体の間隔で保留されたカメラは、クールダウンを消費せず間隔明けに通知される
    (別のカメラ名で連投して本物のカメラの通知を長時間止める、ということができない)。"""
    clock = Clock()
    notifier = RecordingNotifier()
    pipeline = DetectionPipeline(StubDetector(), [notifier], ImageStorage(tmp_path),
                                 cooldown_sec=600, min_consecutive_hits=1, clock=clock,
                                 notify_min_interval_sec=60)
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    assert pipeline.process(frame, "attacker").notified == {"dog"}
    clock.t = 10
    assert pipeline.process(frame, "garden").notified == set()   # 保留
    clock.t = 61
    assert pipeline.process(frame, "garden").notified == {"dog"}  # 600 秒待たずに通知
    assert "[garden]" in notifier.sent[-1].message


def test_pipeline_caps_number_of_sources(tmp_path):
    pipeline = DetectionPipeline(StubDetector(), [], ImageStorage(tmp_path),
                                 cooldown_sec=600, max_sources=3)
    for i in range(10):
        pipeline.gate_for(f"cam{i}")
    assert list(pipeline._gates) == ["cam7", "cam8", "cam9"]


def test_storage_keeps_max_files(tmp_path):
    storage = ImageStorage(tmp_path, max_files=2)
    img = np.zeros((10, 10, 3), dtype=np.uint8)
    for _ in range(4):
        storage.save(img, "dog")
    assert len(list(tmp_path.glob("*/*.jpg"))) == 2


class NoFrameCamera:
    def read(self):
        return None

    def close(self):
        pass


def test_run_once_reports_when_no_frame_was_processed(tmp_path, caplog):
    notifier = RecordingNotifier()
    processed = run(Settings(_env_file=None), NoFrameCamera(), StubDetector(), [notifier],
                    ImageStorage(tmp_path), threading.Event(), once=True)
    assert processed is False and notifier.sent == []
    assert "コマを取得できませんでした" in caplog.text


def test_run_once_returns_true_when_a_frame_was_processed(tmp_path):
    assert run(Settings(_env_file=None), StubCamera(), StubDetector(), [],
               ImageStorage(tmp_path), threading.Event(), once=True, dry_run=True) is True


def test_cli_once_fails_when_the_camera_gives_nothing(tmp_path, monkeypatch):
    # 1 コマも処理できなかったのに、成功 (終了コード 0) で終わらない (Codex の指摘)
    import poopcam.main as m

    monkeypatch.setattr(m, "get_settings", lambda: Settings(_env_file=None, storage_dir=tmp_path))
    monkeypatch.setattr(m, "build_detector", lambda s: StubDetector())
    monkeypatch.setattr(m, "open_camera", lambda s: NoFrameCamera())
    monkeypatch.setattr(m.signal, "signal", lambda *a: None)
    with pytest.raises(SystemExit) as e:
        m.cli(["--once", "--dry-run"])
    assert e.value.code == 1


def test_a_stalled_rtsp_stream_does_not_add_up_consecutive_hits(tmp_path):
    """映像が止まり、同じ 1 コマしかないとき、「3 回続けて検出」にならない (Codex の指摘)。

    以前は read() が同じコマを返し続け、1 コマの誤検出で通知が出ていた。
    """
    from poopcam.camera import RtspCamera

    class OneFrame:
        def __init__(self):
            self.reads = [(True, np.zeros((48, 64, 3), dtype=np.uint8))]

        def isOpened(self):  # noqa: N802
            return True

        def read(self):
            return self.reads.pop(0) if self.reads else (False, None)

        def release(self):
            pass

    camera = RtspCamera("rtsp://cam/stream", capture_factory=lambda _u: OneFrame(),
                        autostart=False, frame_wait_sec=0, first_frame_wait_sec=0)
    camera.step()                                   # 1 コマだけ届いて、映像が止まった
    stop = threading.Event()

    class StopAfter:
        """5 回読んだら監視を止める。"""

        def __init__(self):
            self.count = 0

        def read(self):
            self.count += 1
            if self.count >= 5:
                stop.set()
            return camera.read()

        def close(self):
            camera.close()

    notifier = RecordingNotifier()
    run(Settings(_env_file=None, detection_interval_sec=0.01, min_consecutive_hits=3),
        StopAfter(), StubDetector(), [notifier], ImageStorage(tmp_path), stop)
    assert notifier.sent == []
