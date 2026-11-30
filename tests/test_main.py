"""main.py の通知判定 (連続検出・クールダウン) とループのテスト。"""

import threading

import numpy as np

from poop_detector.config import Settings
from poop_detector.detector import Detection
from poop_detector.main import run
from poop_detector.pipeline import DetectionPipeline, NotificationGate
from poop_detector.storage import ImageStorage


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
