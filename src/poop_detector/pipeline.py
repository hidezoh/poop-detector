"""1 フレームを「検出 → 通知判定 → 画像保存 → 通知」まで処理する共通パイプライン。

ラズパイのメインループ (main.py) と、スマホから画像を受ける FastAPI サーバー (server.py) の
両方から使う。カメラ (source) ごとに連続検出数とクールダウンを別々に数える。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from poop_detector.detector import Detection, Detector, draw_detections
from poop_detector.notify import Notification, Notifier, send_all
from poop_detector.storage import ImageStorage, SavedImage

logger = logging.getLogger(__name__)


class NotificationGate:
    """連続検出数とクールダウンで、通知するかどうかを判定する。"""

    def __init__(self, cooldown_sec: float, min_consecutive_hits: int = 1,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.cooldown_sec = cooldown_sec
        self.min_hits = min_consecutive_hits
        self.clock = clock
        self._hits: dict[str, int] = {}
        self._last_notified: dict[str, float] = {}

    def update(self, labels: set[str]) -> set[str]:
        """今回のフレームで検出したラベルを渡し、通知すべきラベルを返す。"""
        now = self.clock()
        for label in list(self._hits):
            if label not in labels:
                self._hits[label] = 0  # 途切れたらリセット
        to_notify: set[str] = set()
        for label in labels:
            self._hits[label] = self._hits.get(label, 0) + 1
            if self._hits[label] < self.min_hits:
                continue
            last = self._last_notified.get(label)
            if last is None or now - last >= self.cooldown_sec:
                self._last_notified[label] = now
                to_notify.add(label)
        return to_notify


@dataclass
class FrameResult:
    detections: list[Detection]
    notified: set[str] = field(default_factory=set)
    saved: SavedImage | None = None
    inference_ms: float = 0.0


def format_notification(detections: list[Detection], labels: set[str],
                        source: str | None = None) -> Notification:
    hits = [d for d in detections if d.label in labels]
    summary = ", ".join(f"{d.label} ({d.confidence:.0%})" for d in hits)
    where = f" [{source}]" if source else ""
    return Notification(
        title="🐶 フンを検出しました",
        message=f"{time.strftime('%Y-%m-%d %H:%M:%S')}{where} に検出: {summary}",
    )


class DetectionPipeline:
    def __init__(self, detector: Detector, notifiers: list[Notifier], storage: ImageStorage,
                 cooldown_sec: float, min_consecutive_hits: int = 1, dry_run: bool = False,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.detector = detector
        self.notifiers = notifiers
        self.storage = storage
        self.cooldown_sec = cooldown_sec
        self.min_hits = min_consecutive_hits
        self.dry_run = dry_run
        self.clock = clock
        self._gates: dict[str, NotificationGate] = {}
        # サーバーでは複数のスマホから同時に呼ばれるので、判定・保存・通知は直列にする
        self._lock = threading.Lock()

    def gate_for(self, source: str) -> NotificationGate:
        if source not in self._gates:
            self._gates[source] = NotificationGate(self.cooldown_sec, self.min_hits, self.clock)
        return self._gates[source]

    def process(self, frame: np.ndarray, source: str = "default") -> FrameResult:
        started = time.perf_counter()
        detections = self.detector.detect(frame)  # ONNX Runtime の run はスレッドセーフ
        inference_ms = (time.perf_counter() - started) * 1000
        if detections:
            logger.debug("[%s] 検出: %s", source, detections)

        with self._lock:
            to_notify = self.gate_for(source).update({d.label for d in detections})
            if not to_notify:
                return FrameResult(detections, inference_ms=inference_ms)
            base = format_notification(detections, to_notify,
                                       None if source == "default" else source)
            saved = self.storage.save(draw_detections(frame, detections),
                                      "_".join(sorted(to_notify)))
            notification = Notification(base.title, base.message, saved.path, saved.url)
            logger.info("%s (画像: %s)", notification.message, saved.path)
            if not self.dry_run:
                send_all(self.notifiers, notification)
        return FrameResult(detections, to_notify, saved, inference_ms)
