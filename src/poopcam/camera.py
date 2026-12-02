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
from dataclasses import dataclass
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


@dataclass(frozen=True)
class FrameSnapshot:
    """RtspCamera.peek() が返す、最新のコマ。

    frame は読み取り専用 (カメラが持つ配列をそのまま見せるので、書き換えられないようにしてある)。
    seq はそのカメラに届いたコマの通し番号 (1 から)。
    captured_at は届いた時刻 (カメラの clock の値)。
    """

    frame: np.ndarray
    seq: int
    captured_at: float


class RtspCamera:
    """RTSP (Tapo などの IP カメラ) の映像を別スレッドで読み続け、read() で新しい 1 コマを返す。

    cv2.VideoCapture.read() は古いコマから順に返すので、推論の間隔 (数秒) をあけて呼ぶと、
    どんどん遅れた映像になる。読み続けるスレッドを置き、切れたら自動でつなぎ直す。
    URL にはパスワードが入るので、ログには mask_url() を通したものだけを出す。

    read() は**同じコマを 2 度返さない**。映像が止まったときに、同じ 1 コマを何度も検出して
    「続けて検出した」と数え、誤った通知を出すのを防ぐため。新しいコマが届くまで、
    最初の 1 コマは first_frame_wait_sec (接続に時間がかかる)、その後は frame_wait_sec まで待ち、
    来なければ None を返す。

    peek() は、最新のコマを**消費せずに**見る (サーバーが PWA に配るとき。何人に配っても同じコマ)。
    """

    def __init__(self, url: str, *, stale_after_sec: float = 15.0,
                 reconnect_delay_sec: float = 3.0, frame_wait_sec: float = 2.0,
                 first_frame_wait_sec: float = 15.0,
                 capture_factory: Callable[[str], Any] | None = None,
                 clock: Callable[[], float] = time.monotonic, autostart: bool = True) -> None:
        # RTSP は TCP の方が欠けにくい。利用者が自分で指定していればそれを使う
        os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
        self._url = url
        self._stale_after = stale_after_sec
        self._reconnect_delay = reconnect_delay_sec
        self._frame_wait = frame_wait_sec
        self._first_frame_wait = first_frame_wait_sec
        self._capture_factory = capture_factory or (
            lambda u: cv2.VideoCapture(u, cv2.CAP_FFMPEG))
        self._clock = clock
        # 新しいコマが届いたことを、待っている read() に知らせる
        self._cond = threading.Condition()
        self._frame: np.ndarray | None = None
        self._frame_at = 0.0
        self._received = 0   # 届いたコマの通し番号
        self._delivered = 0  # read() が最後に返したコマの通し番号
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
            with self._cond:
                self._frame = frame
                self._frame_at = self._clock()
                self._received += 1
                self._cond.notify_all()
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
        try:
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
        finally:
            # 接続は、読んでいるこのスレッドが閉じる。close() の待ち時間より cap.read() が長く
            # かかっても、読み終わったところで閉じる (サーバーは閉じて開き直すので、残すと
            # カメラへの接続が増えていく。Tapo は同時につなげる数に上限がある)
            self._drop_capture()

    def read(self) -> np.ndarray | None:
        """まだ返していない、最新の 1 コマ。

        新しいコマが届くまで待ち (最初の 1 コマは first_frame_wait_sec、その後は frame_wait_sec)、
        届かない・閉じた・届いたコマが古すぎる (stale_after_sec) ときは None。
        """
        wait = self._first_frame_wait if self._delivered == 0 else self._frame_wait
        deadline = time.monotonic() + wait
        with self._cond:
            while self._received == self._delivered and not self._stop.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(remaining)
            if self._received == self._delivered or self._frame is None:
                return None  # 閉じた
            if self._clock() - self._frame_at > self._stale_after:
                return None
            self._delivered = self._received
            return self._frame.copy()

    def peek(self) -> FrameSnapshot | None:
        """最新のコマを、消費せずに見る。まだ 1 コマも届いていなければ None。

        待たない。read() が返したかに関わらず、新しいコマが届くまでは、何度呼んでも同じコマ
        (同じ seq) を返す。古すぎるかは、captured_at を見て呼び出し側が決める。
        コピーしない (4K だと 1 コマ 25MB) 代わりに、読み取り専用にして渡す。
        """
        with self._cond:
            if self._frame is None:
                return None
            view = self._frame.view()
            view.flags.writeable = False
            return FrameSnapshot(view, self._received, self._frame_at)

    def close(self, timeout: float = 5.0) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()  # 待っている read() を起こす
        if self._thread is not None:
            # 接続はスレッドが終わるときに閉じる (_loop)。cap.read() で止まっていれば、
            # 待ちきれずに戻るが、読み終わったところでスレッドが閉じる
            self._thread.join(timeout=timeout)
            return
        self._drop_capture()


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


class VideoFileCamera:
    """録画を、カメラの代わりに流す疑似カメラ (--video。録画で動作を確かめる用)。

    read() のたびに、動画の時刻で interval_sec ごとのコマ (0 秒、1 秒、2 秒…) を返す。
    動画が終わったら None を返し、finished を True にする。clock() は、最後に返したコマの
    動画の時刻 (秒)。待たずに流しても、連続検出・クールダウンを、動画の時間どおりに数えられる。
    """

    def __init__(self, path: str, interval_sec: float = 1.0) -> None:
        if interval_sec <= 0:
            raise ValueError("interval_sec は 0 より大きくしてください")
        self._cap = cv2.VideoCapture(path)
        if not self._cap.isOpened():
            raise FileNotFoundError(f"動画を開けません: {path}")
        self._interval = interval_sec
        self._next = 0.0
        self._now = 0.0
        self.finished = False

    def read(self) -> np.ndarray | None:
        while not self.finished:
            ok, frame = self._cap.read()
            if not ok or frame is None:
                self.finished = True
                break
            # fps の記録は当てにならないことがあるので、コマの時刻で数える
            t = self._cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if t >= self._next - 1e-6:
                self._now = t
                self._next = (int(t / self._interval + 1e-6) + 1) * self._interval
                return frame
        return None

    def clock(self) -> float:
        return self._now

    def close(self) -> None:
        self._cap.release()


class LoopingVideoCapture:
    """録画を、RTSP のカメラの代わりに流す (cv2.VideoCapture と同じ isOpened / read / release)。

    poopcam-server --video 用 (本物のカメラなしで、映像を配る API を確かめる)。RtspCamera の
    capture_factory に渡す。動画の fps に合わせて 1 コマずつ返し (待たずに読むと、本物のカメラより
    速く進む)、終わったら最初に戻る。
    """

    def __init__(self, path: str, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._path = path
        self._clock = clock
        self._sleep = sleep
        self._cap = cv2.VideoCapture(path)
        fps = self._cap.get(cv2.CAP_PROP_FPS) if self._cap.isOpened() else 0
        # fps の記録がない・おかしい動画は、10 fps として流す
        self._period = 1 / fps if 0 < fps <= 240 else 0.1
        self._next: float | None = None

    def isOpened(self) -> bool:  # noqa: N802 (cv2 の名前に合わせる)
        return self._cap.isOpened()

    def read(self) -> tuple[bool, np.ndarray | None]:
        now = self._clock()
        if self._next is not None and now < self._next:
            self._sleep(self._next - now)
            now = self._next
        self._next = now + self._period
        ok, frame = self._cap.read()
        if not ok or frame is None:  # 終わったら、開き直して最初から
            self._cap.release()
            self._cap = cv2.VideoCapture(self._path)
            ok, frame = self._cap.read()
        return ok, frame

    def release(self) -> None:
        self._cap.release()


def open_camera(settings: Settings) -> Camera:
    if settings.camera_backend == "rtsp":
        if settings.rtsp_url is None:
            raise ValueError("CAMERA_BACKEND=rtsp には RTSP_URL の設定が必要です")
        return RtspCamera(settings.rtsp_url.get_secret_value())
    if settings.camera_backend == "picamera2":
        return PiCamera2Camera(settings.frame_width, settings.frame_height)
    return OpenCVCamera(settings.camera_index, settings.frame_width, settings.frame_height)
