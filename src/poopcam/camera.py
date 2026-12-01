"""カメラキャプチャ。USB カメラ (OpenCV)・ラズパイカメラ (picamera2)・IP カメラ (RTSP) に対応する。

どれも BGR の numpy 配列 (OpenCV 形式) を返す。
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

import cv2
import numpy as np

from poopcam.config import Settings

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


def mask_url(url: str) -> str:
    """ログに出してよい形 (スキームとホスト:ポートだけ) にする。

    認証情報・パス・クエリは出さない (カメラによっては、パスやクエリにも秘密が入る)。
    パスワードに @ や / ? # が入っていても漏れないよう、最後の @ より後ろだけをホストとして扱う。
    URL の形でなければ、中身を出さない。
    """
    scheme, sep, rest = url.partition("://")
    if not sep:
        return "***"
    host = re.split(r"[/?#]", rest.rpartition("@")[2], maxsplit=1)[0]
    return f"{scheme}://{host}"


class RtspCamera:
    """RTSP (Tapo などの IP カメラ) の映像を別スレッドで読み続け、read() で最新の 1 コマを返す。

    cv2.VideoCapture.read() は古いコマから順に返すので、推論の間隔 (数秒) をあけて呼ぶと、
    どんどん遅れた映像になる。読み続けるスレッドを置き、切れたら自動でつなぎ直す。
    URL にはパスワードが入るので、ログには mask_url() を通したものだけを出す。
    """

    def __init__(self, url: str, *, stale_after_sec: float = 15.0,
                 reconnect_delay_sec: float = 3.0,
                 capture_factory: Callable[[str], Any] | None = None,
                 clock: Callable[[], float] = time.monotonic, autostart: bool = True) -> None:
        # RTSP は TCP の方が欠けにくい。利用者が自分で指定していればそれを使う
        os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
        self._url = url
        self._stale_after = stale_after_sec
        self._reconnect_delay = reconnect_delay_sec
        self._capture_factory = capture_factory or (
            lambda u: cv2.VideoCapture(u, cv2.CAP_FFMPEG))
        self._clock = clock
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._frame_at = 0.0
        self._cap: Any = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        if autostart:
            self._thread = threading.Thread(target=self._loop, name="rtsp-reader", daemon=True)
            self._thread.start()

    def step(self) -> bool:
        """接続していなければつなぎ、1 コマ読んで保存する。成功したら True。"""
        if self._cap is None:
            cap = self._capture_factory(self._url)
            if not cap.isOpened():
                cap.release()
                logger.error("RTSP に接続できません: %s", mask_url(self._url))
                return False
            self._cap = cap
            logger.info("RTSP に接続しました: %s", mask_url(self._url))
        ok, frame = self._cap.read()
        if ok and frame is not None:
            with self._lock:
                self._frame = frame
                self._frame_at = self._clock()
            return True
        logger.warning("RTSP のフレーム取得に失敗したので、つなぎ直します: %s", mask_url(self._url))
        self._drop_capture()
        return False

    def _drop_capture(self) -> None:
        cap, self._cap = self._cap, None
        if cap is not None:
            with contextlib.suppress(Exception):
                cap.release()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                ok = self.step()
            except Exception as e:
                # 想定外の例外でスレッドが止まると、映像が二度と来なくなる。
                # 例外のメッセージには URL (パスワード) が入りうるので、型の名前だけをログに出す
                logger.error("RTSP の読み取りで想定外のエラー (%s): つなぎ直します",
                             type(e).__name__)
                self._drop_capture()
                ok = False
            if not ok:
                self._stop.wait(self._reconnect_delay)

    def read(self) -> np.ndarray | None:
        """最新の 1 コマ。まだ届いていない・しばらく途絶えているときは None。"""
        with self._lock:
            if self._frame is None or self._clock() - self._frame_at > self._stale_after:
                return None
            return self._frame.copy()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            if self._thread.is_alive():  # read() で待っている最中は、解放せずに終わらせる
                return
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
    if settings.camera_backend == "rtsp":
        if settings.rtsp_url is None:
            raise ValueError("CAMERA_BACKEND=rtsp には RTSP_URL の設定が必要です")
        return RtspCamera(settings.rtsp_url.get_secret_value())
    if settings.camera_backend == "picamera2":
        return PiCamera2Camera(settings.frame_width, settings.frame_height)
    return OpenCVCamera(settings.camera_index, settings.frame_width, settings.frame_height)
