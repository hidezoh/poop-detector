"""1 フレームを「検出 → 通知判定 → 画像保存 → 通知」まで処理する共通パイプライン。

ラズパイのメインループ (main.py) と、スマホから画像を受ける FastAPI サーバー (server.py) の
両方から使う。カメラ (source) ごとに連続検出数とクールダウンを別々に数える。
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from poopcam.detector import AnyDetector, Detection, draw_detections
from poopcam.notify import Notification, Notifier, send_all
from poopcam.storage import ImageStorage, SavedImage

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

    def ready(self, labels: set[str]) -> set[str]:
        """今回のフレームで検出したラベルを渡し、通知してよいラベルを返す (1 フレーム 1 回呼ぶ)。

        クールダウンの記録はしない。実際に通知したら commit() を呼ぶこと
        (ほかの理由で送らなかったときにクールダウンだけ進むのを防ぐ)。
        """
        now = self.clock()
        for label in list(self._hits):
            if label not in labels:
                self._hits[label] = 0  # 途切れたらリセット
        eligible: set[str] = set()
        for label in labels:
            self._hits[label] = self._hits.get(label, 0) + 1
            if self._hits[label] < self.min_hits:
                continue
            last = self._last_notified.get(label)
            if last is None or now - last >= self.cooldown_sec:
                eligible.add(label)
        return eligible

    def commit(self, labels: set[str]) -> None:
        """通知したラベルのクールダウンを開始する。"""
        now = self.clock()
        for label in labels:
            self._last_notified[label] = now

    def update(self, labels: set[str]) -> set[str]:
        """ready() と commit() をまとめて行う (必ず通知する場合用)。"""
        to_notify = self.ready(labels)
        self.commit(to_notify)
        return to_notify


@dataclass
class FrameResult:
    detections: list[Detection]
    notified: set[str] = field(default_factory=set)
    saved: SavedImage | None = None
    inference_ms: float = 0.0


# 通知の文面に出すときの名前。クラス名 (TARGET_CLASSES と照合する) はそのままにして、
# 表示だけ変える。ここにないクラス (別のモデルの dog など) は、クラス名のまま出す。
# PWA (web-camera/format.js の DISPLAY_LABELS) と同じ
DISPLAY_LABELS = {"Poop": "💩"}


def display_label(label: str) -> str:
    return DISPLAY_LABELS.get(label, label)


def format_notification(detections: list[Detection], labels: set[str],
                        source: str | None = None) -> Notification:
    hits = [d for d in detections if d.label in labels]
    summary = ", ".join(f"{display_label(d.label)} ({d.confidence:.0%})" for d in hits)
    where = f" [{source}]" if source else ""
    return Notification(
        title="🐶 フンを検出しました",
        message=f"{time.strftime('%Y-%m-%d %H:%M:%S')}{where} に検出: {summary}",
    )


class DetectionPipeline:
    """source (カメラ ID) はサーバーでは外部から来る値なので、
    - 状態を持つカメラ数を max_sources で打ち切り (古いものから捨てる)
    - カメラをまたいだ全体の通知間隔 notify_min_interval_sec を設ける
    ことで、ID を変えてクールダウンをすり抜ける・メモリを食い潰すことを防ぐ。
    """

    def __init__(self, detector: AnyDetector, notifiers: list[Notifier], storage: ImageStorage,
                 cooldown_sec: float, min_consecutive_hits: int = 1, dry_run: bool = False,
                 clock: Callable[[], float] = time.monotonic, *,
                 notify_min_interval_sec: float = 0.0, max_sources: int = 32) -> None:
        self.detector = detector
        self.notifiers = notifiers
        self.storage = storage
        self.cooldown_sec = cooldown_sec
        self.min_hits = min_consecutive_hits
        self.dry_run = dry_run
        self.clock = clock
        self.notify_min_interval_sec = notify_min_interval_sec
        self.max_sources = max_sources
        self._gates: OrderedDict[str, NotificationGate] = OrderedDict()
        self._last_notified_at: float | None = None
        # サーバーでは複数のスマホから同時に呼ばれるので、判定・保存・通知は直列にする
        self._lock = threading.Lock()

    def gate_for(self, source: str) -> NotificationGate:
        gate = self._gates.get(source)
        if gate is None:
            gate = NotificationGate(self.cooldown_sec, self.min_hits, self.clock)
            self._gates[source] = gate
            while len(self._gates) > self.max_sources:
                dropped, _ = self._gates.popitem(last=False)
                logger.warning("カメラ数が上限 (%d) を超えたため %s の状態を破棄",
                               self.max_sources, dropped)
        self._gates.move_to_end(source)
        return gate

    def _globally_rate_limited(self) -> bool:
        if self.notify_min_interval_sec <= 0 or self._last_notified_at is None:
            return False
        return self.clock() - self._last_notified_at < self.notify_min_interval_sec

    def process(self, frame: np.ndarray, source: str = "default",
                notify: bool = True) -> FrameResult:
        """notify=False は検出だけ行う (デモ用の画像アップロードなど。通知判定の状態も変えない)。"""
        started = time.perf_counter()
        detections = self.detector.detect(frame)  # ONNX Runtime の run はスレッドセーフ
        inference_ms = (time.perf_counter() - started) * 1000
        if detections:
            logger.debug("[%s] 検出: %s", source, detections)
        if not notify:
            return FrameResult(detections, inference_ms=inference_ms)

        with self._lock:
            gate = self.gate_for(source)
            to_notify = gate.ready({d.label for d in detections})
            if not to_notify:
                return FrameResult(detections, inference_ms=inference_ms)
            if self._globally_rate_limited():
                # このカメラのクールダウンは進めない (間隔が明けたら次のフレームで通知される)
                logger.warning("[%s] 全体の通知間隔 (%.0fs) 内のため通知を保留: %s",
                               source, self.notify_min_interval_sec, sorted(to_notify))
                return FrameResult(detections, inference_ms=inference_ms)
            gate.commit(to_notify)
            self._last_notified_at = self.clock()
            base = format_notification(detections, to_notify,
                                       None if source == "default" else source)
            saved = self.storage.save(draw_detections(frame, detections),
                                      "_".join(sorted(to_notify)))
            notification = Notification(base.title, base.message, saved.path, saved.url)
            logger.info("%s (画像: %s)", notification.message, saved.path)
            if not self.dry_run:
                send_all(self.notifiers, notification)
        return FrameResult(detections, to_notify, saved, inference_ms)
