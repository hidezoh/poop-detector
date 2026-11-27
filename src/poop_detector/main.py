"""メインループ: カメラからフレーム取得 → 検出 → (条件を満たせば) 画像保存して通知。

- DETECTION_INTERVAL_SEC ごとに 1 フレームだけ推論する (ラズパイの CPU 負荷を抑える)。
- MIN_CONSECUTIVE_HITS フレーム連続で検出したときだけ通知する (一瞬の誤検出対策)。
- 通知したクラスは COOLDOWN_SEC の間は再通知しない (同じものを何度も通知しない)。

使い方:
    poop-detector                     # 常時監視
    poop-detector --dry-run           # 通知を送らずログだけ
    poop-detector --image dog.jpg --once --dry-run   # 画像 1 枚で動作確認
"""

from __future__ import annotations

import argparse
import logging
import signal
import threading
import time
from collections.abc import Callable

from poop_detector.camera import Camera, ImageFileCamera, open_camera
from poop_detector.config import Settings, get_settings
from poop_detector.detector import Detection, Detector, draw_detections
from poop_detector.notify import Notification, Notifier, send_all
from poop_detector.storage import ImageStorage

logger = logging.getLogger("poop_detector")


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


def build_notifiers(s: Settings) -> list[Notifier]:
    notifiers: list[Notifier] = []
    if s.line_enabled:
        from poop_detector.notify.line import LineNotifier

        notifiers.append(LineNotifier(s.line_channel_access_token.get_secret_value(), s.line_to))
    if s.fcm_enabled:
        from poop_detector.notify.fcm import FcmNotifier, service_account_token_provider

        notifiers.append(FcmNotifier(
            s.fcm_project_id,
            service_account_token_provider(s.fcm_service_account_file),
            device_tokens=s.fcm_device_tokens,
            topic=s.fcm_topic,
        ))
    if not notifiers:
        logger.warning("通知先が設定されていません (.env の LINE_* / FCM_* を確認)")
    return notifiers


def format_message(detections: list[Detection], labels: set[str]) -> Notification:
    hits = [d for d in detections if d.label in labels]
    summary = ", ".join(f"{d.label} ({d.confidence:.0%})" for d in hits)
    return Notification(
        title="🐶 フンを検出しました",
        message=f"{time.strftime('%Y-%m-%d %H:%M:%S')} に検出: {summary}",
    )


def run(settings: Settings, camera: Camera, detector: Detector, notifiers: list[Notifier],
        storage: ImageStorage, stop_event: threading.Event, *, once: bool = False,
        dry_run: bool = False) -> None:
    gate = NotificationGate(settings.cooldown_sec,
                            1 if once else settings.min_consecutive_hits)
    logger.info("監視を開始: 対象=%s 間隔=%.1fs クールダウン=%.0fs",
                sorted(detector.target_classes or []), settings.detection_interval_sec,
                settings.cooldown_sec)
    while not stop_event.is_set():
        started = time.monotonic()
        frame = camera.read()
        if frame is not None:
            detections = detector.detect(frame)
            if detections:
                logger.debug("検出: %s", detections)
            to_notify = gate.update({d.label for d in detections})
            if to_notify:
                notification = format_message(detections, to_notify)
                saved = storage.save(draw_detections(frame, detections),
                                     "_".join(sorted(to_notify)))
                notification = Notification(notification.title, notification.message,
                                            saved.path, saved.url)
                logger.info("%s (画像: %s)", notification.message, saved.path)
                if not dry_run:
                    send_all(notifiers, notification)
        if once:
            break
        elapsed = time.monotonic() - started
        stop_event.wait(max(0.0, settings.detection_interval_sec - elapsed))
    logger.info("監視を終了します")


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="犬のフン検出・通知")
    parser.add_argument("--dry-run", action="store_true", help="通知を送らない")
    parser.add_argument("--once", action="store_true", help="1 フレームだけ処理して終了")
    parser.add_argument("--image", help="カメラの代わりに画像ファイルを使う (動作確認用)")
    args = parser.parse_args(argv)

    settings = get_settings()
    logging.basicConfig(level=settings.log_level,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    stop_event = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):  # systemd の停止に対応
        signal.signal(sig, lambda *_: stop_event.set())

    detector = Detector.from_model_path(
        settings.model_path,
        num_threads=settings.num_threads,
        target_classes=settings.target_classes,
        confidence_threshold=settings.confidence_threshold,
        iou_threshold=settings.iou_threshold,
        input_size=settings.input_size,
    )
    camera = ImageFileCamera(args.image) if args.image else open_camera(settings)
    try:
        run(settings, camera, detector, [] if args.dry_run else build_notifiers(settings),
            ImageStorage.from_settings(settings), stop_event,
            once=args.once, dry_run=args.dry_run)
    finally:
        camera.close()


if __name__ == "__main__":
    cli()
