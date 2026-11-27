"""カメラキャプチャ。USB カメラ (OpenCV) とラズパイカメラ (picamera2) の両方に対応する。

どちらも BGR の numpy 配列 (OpenCV 形式) を返す。
"""

from __future__ import annotations

import logging
import time
from typing import Protocol

import cv2
import numpy as np

from poop_detector.config import Settings

logger = logging.getLogger(__name__)


class Camera(Protocol):
    def read(self) -> np.ndarray | None:
        """1 フレームを BGR で返す。取れなければ None。"""

    def close(self) -> None: ...


class OpenCVCamera:
    """cv2.VideoCapture を使う USB カメラ。読み取りに失敗が続いたら開き直す。"""

    def __init__(self, index: int = 0, width: int = 1280, height: int = 720,
                 max_failures: int = 5) -> None:
        self.index = index
        self.width = width
        self.height = height
        self.max_failures = max_failures
        self._failures = 0
        self._cap: cv2.VideoCapture | None = None
        self._open()

    def _open(self) -> None:
        if self._cap is not None:
            self._cap.release()
        cap = cv2.VideoCapture(self.index)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        # バッファに古いフレームを溜めない (間隔をあけて読むため)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        if not cap.isOpened():
            logger.error("カメラ %s を開けませんでした", self.index)
        self._cap = cap
        self._failures = 0

    def read(self) -> np.ndarray | None:
        assert self._cap is not None
        ok, frame = self._cap.read()
        if ok and frame is not None:
            self._failures = 0
            return frame
        self._failures += 1
        logger.warning("フレーム取得に失敗 (%d/%d)", self._failures, self.max_failures)
        if self._failures >= self.max_failures:
            logger.info("カメラを開き直します")
            time.sleep(1.0)
            self._open()
        return None

    def close(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None


class PiCamera2Camera:
    """ラズパイのカメラモジュール (libcamera / picamera2)。

    picamera2 は apt の python3-picamera2 で入れ、venv は --system-site-packages で作る。
    """

    def __init__(self, width: int = 1280, height: int = 720) -> None:
        from picamera2 import Picamera2  # ラズパイでのみ import できる

        self._cam = Picamera2()
        # "RGB888" は picamera2 では BGR 順の配列になる (OpenCV とそのまま互換)
        config = self._cam.create_video_configuration(
            main={"size": (width, height), "format": "RGB888"}
        )
        self._cam.configure(config)
        self._cam.start()
        time.sleep(1.0)  # 露出が安定するまで待つ

    def read(self) -> np.ndarray | None:
        try:
            return self._cam.capture_array("main")
        except Exception:
            logger.exception("picamera2 のフレーム取得に失敗")
            return None

    def close(self) -> None:
        self._cam.stop()
        self._cam.close()


class ImageFileCamera:
    """1 枚の画像を返し続ける疑似カメラ。動作確認 (--image) 用。"""

    def __init__(self, path: str) -> None:
        frame = cv2.imread(path)
        if frame is None:
            raise FileNotFoundError(f"画像を読めません: {path}")
        self._frame = frame

    def read(self) -> np.ndarray | None:
        return self._frame.copy()

    def close(self) -> None:
        pass


def open_camera(settings: Settings) -> Camera:
    if settings.camera_backend == "picamera2":
        return PiCamera2Camera(settings.frame_width, settings.frame_height)
    return OpenCVCamera(settings.camera_index, settings.frame_width, settings.frame_height)
