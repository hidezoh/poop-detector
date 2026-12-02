"""メインループ (ラズパイモード): カメラ → 検出 → (条件を満たせば) 画像保存して通知。

- DETECTION_INTERVAL_SEC ごとに 1 フレームだけ推論する (ラズパイの CPU 負荷を抑える)。
- MIN_CONSECUTIVE_HITS フレーム連続で検出したら通知する
  (既定の 1 は、見つけたらすぐ。2 以上は一瞬の誤検出対策)。
- 通知したクラスは COOLDOWN_SEC の間は再通知しない (同じものを何度も通知しない)。
検出〜通知の本体は pipeline.DetectionPipeline (スマホモードの server.py と共通)。

使い方:
    poopcam                     # 常時監視
    poopcam --dry-run           # 通知を送らずログだけ
    poopcam --image dog.jpg --once --dry-run   # 画像 1 枚で動作確認
    poopcam --video rec.mp4 --dry-run          # 録画をカメラの代わりに流して確かめる
"""

from __future__ import annotations

import argparse
import logging
import signal
import threading
import time
from collections.abc import Callable
from pathlib import Path

from poopcam.camera import Camera, ImageFileCamera, VideoFileCamera, open_camera
from poopcam.config import Settings, get_settings
from poopcam.detector import AnyDetector, Detector, TiledDetector
from poopcam.model_update import ModelUpdater
from poopcam.notify import Notifier
from poopcam.pipeline import DetectionPipeline
from poopcam.storage import ImageStorage

logger = logging.getLogger("poopcam")


def build_notifiers(s: Settings) -> list[Notifier]:
    notifiers: list[Notifier] = []
    if s.line_enabled:
        from poopcam.notify.line import LineNotifier

        notifiers.append(LineNotifier(s.line_channel_access_token.get_secret_value(), s.line_to))
    if s.fcm_enabled:
        from poopcam.notify.fcm import FcmNotifier, service_account_token_provider

        notifiers.append(FcmNotifier(
            s.fcm_project_id,
            service_account_token_provider(s.fcm_service_account_file),
            device_tokens=s.fcm_device_tokens,
            topic=s.fcm_topic,
        ))
    if not notifiers:
        logger.warning("通知先が設定されていません (.env の LINE_* / FCM_* を確認)")
    return notifiers


def build_detector(s: Settings, model_path: Path | None = None) -> AnyDetector:
    """model_path (なければ MODEL_PATH) のモデルから検出器を作り、.env のタイルの分け方で包む。"""
    detector = Detector.from_model_path(
        model_path or s.model_path,
        num_threads=s.num_threads,
        target_classes=s.target_classes,
        confidence_threshold=s.confidence_threshold,
        iou_threshold=s.iou_threshold,
        input_size=s.input_size,
    )
    if s.detect_roi is None and s.detect_tile_cols == 1 and s.detect_tile_rows == 1:
        return detector
    roi = tuple(s.detect_roi) if s.detect_roi else (0.0, 0.0, 1.0, 1.0)
    tiles = s.detect_tile_cols * s.detect_tile_rows
    full = s.detect_tile_full and tiles > 1
    logger.info("検出範囲=%s タイル=%dx%d%s (推論は 1 回の検出あたり %d 回)",
                roi, s.detect_tile_cols, s.detect_tile_rows, " + 範囲全体" if full else "",
                tiles + full)
    return TiledDetector(detector, roi, s.detect_tile_cols, s.detect_tile_rows,
                         s.detect_tile_overlap, full=s.detect_tile_full)


def setup_logging(s: Settings) -> None:
    logging.basicConfig(level=s.log_level,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def run(settings: Settings, camera: Camera, detector: AnyDetector | list[AnyDetector],
        notifiers: list[Notifier], storage: ImageStorage, stop_event: threading.Event, *,
        once: bool = False,
        dry_run: bool = False, clock: Callable[[], float] | None = None,
        paced: bool = True, updater: ModelUpdater | None = None) -> bool:
    """カメラから一定間隔で検出する。1 コマでも処理できたら True を返す。

    detector: 起動時の検出器。1 つだけ入れたリストで渡すと、取り出して空にする。呼ぶ側に残さない
        ため (引数で渡すと、呼ぶ側にも終わるまで残る)。差し替えたあとに、使わなくなった起動時の
        セッション (とモデルのメモリ) を持ち続けないように。
    clock: 通知の判定 (連続検出・クールダウン) に使う時計。録画を流すときは、動画の時刻を渡す。
    paced: False なら、間隔を待たずに次のコマを読む (録画を流すとき)。
    updater: 渡すと (MODEL_UPDATE=auto)、別のスレッドで一覧ファイルを確かめ、新しいモデルの準備が
        できたら、コマの切れ目で差し替える。
    カメラに finished があって True になったら (録画の終わり)、終わる。
    """
    if isinstance(detector, list):
        detector = detector.pop()
    pipeline = DetectionPipeline(
        detector, notifiers, storage, settings.cooldown_sec,
        1 if once else settings.min_consecutive_hits, dry_run=dry_run,
        clock=clock or time.monotonic,
        notify_min_interval_sec=settings.notify_min_interval_sec,
    )
    logger.info("監視を開始: 対象=%s 間隔=%.1fs クールダウン=%.0fs",
                sorted(detector.target_classes or []), settings.detection_interval_sec,
                settings.cooldown_sec)
    del detector  # ここからは pipeline.detector だけを使う (差し替えたら、起動時のものを手放す)
    if updater is not None:
        updater.start_background(stop_event)
    frames = detected = notified = 0
    while not stop_event.is_set():
        if updater is not None:
            updater.apply_pending(pipeline)  # 差し替えは、推論していないコマの切れ目で行う
        started = time.monotonic()
        frame = camera.read()
        if frame is not None:
            result = pipeline.process(frame)
            frames += 1
            detected += bool(result.detections)
            if result.notified:
                notified += 1
                if clock is not None:
                    logger.info("動画の %.1f 秒の時点で通知: %s", clock(), sorted(result.notified))
        elif getattr(camera, "finished", False):
            break  # 録画の終わり
        elif once:
            logger.error("カメラからコマを取得できませんでした (--once)")
        if once:
            break
        if paced:
            elapsed = time.monotonic() - started
            stop_event.wait(max(0.0, settings.detection_interval_sec - elapsed))
    logger.info("監視を終了します (処理 %d コマ、検出あり %d コマ、通知 %d 回)",
                frames, detected, notified)
    return frames > 0


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="犬のフン検出・通知 (ラズパイ / USB カメラ)")
    parser.add_argument("--dry-run", action="store_true", help="通知を送らない")
    parser.add_argument("--once", action="store_true", help="1 フレームだけ処理して終了")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--image", help="カメラの代わりに画像ファイルを使う (動作確認用)")
    source.add_argument(
        "--video", help="カメラの代わりに録画を流す (確かめる用)。待たずに流し、"
        "DETECTION_INTERVAL_SEC ごとのコマを処理する。連続検出・クールダウンは動画の時刻で数える")
    args = parser.parse_args(argv)

    settings = get_settings()
    setup_logging(settings)

    stop_event = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):  # systemd の停止に対応
        signal.signal(sig, lambda *_: stop_event.set())

    # MODEL_UPDATE=auto なら、前に取得したモデル (なければ MODEL_PATH) で動き出す
    updater = (ModelUpdater(settings, build=build_detector)
               if settings.model_update == "auto" else None)
    # 起動時の検出器は、ここに残さずに run へ渡す (リストで渡し、run が取り出す)
    initial = [updater.load_initial() if updater else build_detector(settings)]
    camera: Camera
    if args.image:
        camera = ImageFileCamera(args.image)
    elif args.video:
        camera = VideoFileCamera(args.video, settings.detection_interval_sec)
    else:
        camera = open_camera(settings)
    clock = camera.clock if isinstance(camera, VideoFileCamera) else None
    # 一覧ファイルを確かめ続けるのは、カメラで監視するときだけ (画像・録画・--once では確かめない)
    live = not (args.image or args.video or args.once)
    try:
        processed = run(settings, camera, initial,
                        [] if args.dry_run else build_notifiers(settings),
                        ImageStorage.from_settings(settings), stop_event,
                        once=args.once, dry_run=args.dry_run, clock=clock,
                        paced=clock is None, updater=updater if live else None)
    finally:
        camera.close()
    if args.once and not processed:
        raise SystemExit(1)  # 1 コマも処理できなかったのに、成功で終わらない


if __name__ == "__main__":
    cli()
