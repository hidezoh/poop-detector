"""VideoFileCamera と、録画を流すとき (--video) のメインループのテスト。小さな合成動画を使う。"""

import threading
from pathlib import Path

import cv2
import numpy as np
import pytest

from poopcam.camera import LoopingVideoCapture, VideoFileCamera
from poopcam.config import Settings
from poopcam.detector import Detection
from poopcam.main import run
from poopcam.storage import ImageStorage

FPS = 10


def make_video(path: Path, seconds: float = 4.0, poop_from: float | None = None) -> Path:
    """コマの左上に、コマ番号を明るさで書いた動画。poop_from 秒からは、明るい四角 (フン) が写る。"""
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (160, 120))
    if not writer.isOpened():
        pytest.skip("この環境では mp4 を書き出せません")
    for i in range(int(seconds * FPS)):
        frame = np.zeros((120, 160, 3), np.uint8)
        frame[:20, :20] = min(255, i * 5)
        if poop_from is not None and i / FPS >= poop_from:
            frame[60:80, 60:80] = 255
        writer.write(frame)
    writer.release()
    return path


def test_returns_one_frame_per_interval_of_video_time_and_then_finishes(tmp_path):
    cam = VideoFileCamera(str(make_video(tmp_path / "v.mp4")), interval_sec=1.0)
    times = []
    while cam.read() is not None:
        times.append(round(cam.clock(), 1))
    assert times == [0.0, 1.0, 2.0, 3.0]                  # 4 秒の動画を 1 秒ごと
    assert cam.finished and cam.read() is None
    cam.close()


def test_missing_video_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        VideoFileCamera(str(tmp_path / "none.mp4"))


def test_interval_must_be_positive(tmp_path):
    with pytest.raises(ValueError):
        VideoFileCamera(str(make_video(tmp_path / "v.mp4")), interval_sec=0)


class BrightSquareDetector:
    """明るい四角 (フン) が写っていれば、Poop を返す。"""

    target_classes = {"Poop"}

    def detect(self, frame):
        if frame[70, 70].mean() > 200:
            return [Detection("Poop", 0.9, (60, 60, 80, 80))]
        return []


class RecordingNotifier:
    name = "rec"

    def __init__(self):
        self.sent = []

    def send(self, n):
        self.sent.append(n)


def test_run_streams_a_video_and_counts_hits_in_video_time(tmp_path, caplog):
    caplog.set_level("INFO")
    # 10 秒の動画。3 秒目からフンが写る。1 秒ごとに処理し、3 回続けて見つけたら通知する
    cam = VideoFileCamera(str(make_video(tmp_path / "v.mp4", seconds=10, poop_from=3.0)), 1.0)
    notifier = RecordingNotifier()
    settings = Settings(_env_file=None, detection_interval_sec=1.0, min_consecutive_hits=3,
                        cooldown_sec=600, notify_min_interval_sec=0)
    processed = run(settings, cam, BrightSquareDetector(), [notifier],
                    ImageStorage(tmp_path / "captures"), threading.Event(),
                    clock=cam.clock, paced=False)
    assert processed is True
    assert len(notifier.sent) == 1                        # クールダウン (600 秒) の間は 1 回だけ
    assert "動画の 5.0 秒の時点で通知" in caplog.text     # 3・4・5 秒目で 3 回続けて見つけた
    assert "処理 10 コマ、検出あり 7 コマ、通知 1 回" in caplog.text


def test_cooldown_is_counted_in_video_time(tmp_path):
    # 待たずに流しても、クールダウンは動画の時刻で数える (壁の時計では一瞬で終わってしまう)
    cam = VideoFileCamera(str(make_video(tmp_path / "v.mp4", seconds=10, poop_from=0.0)), 1.0)
    notifier = RecordingNotifier()
    settings = Settings(_env_file=None, detection_interval_sec=1.0, min_consecutive_hits=1,
                        cooldown_sec=4, notify_min_interval_sec=0)
    run(settings, cam, BrightSquareDetector(), [notifier], ImageStorage(tmp_path / "c"),
        threading.Event(), clock=cam.clock, paced=False)
    assert len(notifier.sent) == 3                        # 0 秒、4 秒、8 秒


def test_cli_video_runs_to_the_end_without_waiting(tmp_path, monkeypatch, caplog):
    import time

    import poopcam.main as m

    caplog.set_level("INFO")
    video = make_video(tmp_path / "v.mp4", seconds=10, poop_from=3.0)
    monkeypatch.setattr(m, "get_settings", lambda: Settings(
        _env_file=None, storage_dir=tmp_path / "captures", detection_interval_sec=1.0))
    monkeypatch.setattr(m, "build_detector", lambda s: BrightSquareDetector())
    monkeypatch.setattr(m.signal, "signal", lambda *a: None)
    monkeypatch.setattr(m, "setup_logging", lambda s: None)
    started = time.monotonic()
    m.cli(["--video", str(video), "--dry-run"])
    assert time.monotonic() - started < 5                 # 10 秒の動画を、待たずに流す
    assert "処理 10 コマ" in caplog.text


def test_cli_image_and_video_cannot_be_used_together(tmp_path):
    import poopcam.main as m

    with pytest.raises(SystemExit):
        m.cli(["--image", "a.jpg", "--video", "b.mp4"])


class FakeTime:
    """LoopingVideoCapture の時計と sleep。sleep した分だけ時計が進む。"""

    def __init__(self):
        self.t = 0.0
        self.slept = 0.0

    def clock(self):
        return self.t

    def sleep(self, sec):
        self.slept += sec
        self.t += sec


def brightness(frame) -> float:
    return float(frame[:20, :20].mean())


def test_looping_capture_paces_by_fps_and_starts_over(tmp_path):
    t = FakeTime()
    cap = LoopingVideoCapture(str(make_video(tmp_path / "v.mp4", seconds=2.0)),
                              clock=t.clock, sleep=t.sleep)
    assert cap.isOpened()
    frames = [cap.read() for _ in range(2 * FPS + 1)]
    assert all(ok and f is not None for ok, f in frames)
    # 1 コマごとに 1/fps 秒待つ (最初は待たない)。21 コマで 2 秒
    assert t.slept == pytest.approx(2 * FPS / FPS)
    assert brightness(frames[-2][1]) > 80                # 最後のコマ
    assert brightness(frames[-1][1]) < 10                # 終わったら最初のコマに戻る
    cap.release()


def test_looping_capture_does_not_wait_when_reading_is_slow(tmp_path):
    t = FakeTime()
    cap = LoopingVideoCapture(str(make_video(tmp_path / "v.mp4", seconds=1.0)),
                              clock=t.clock, sleep=t.sleep)
    cap.read()
    t.t += 1.0                                           # 読む側が遅れたら
    cap.read()
    assert t.slept == 0                                  # 待たずに次のコマを返す
    cap.release()


def test_looping_capture_of_a_missing_file_is_not_opened(tmp_path):
    cap = LoopingVideoCapture(str(tmp_path / "none.mp4"))
    assert not cap.isOpened()
    cap.release()
