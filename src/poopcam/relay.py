"""サーバーにつないだカメラ (RTSP。Tapo など) の映像を、見ている人がいる間だけ読み、
最新のコマを JPEG で配る。

ブラウザは RTSP を受け取れないので、poopcam-server が中継する (GET /api/frame。#44)。

- 見ている人がいる間だけ読む。最初の要求でカメラにつなぎ、idle_close_sec のあいだ要求がなければ
  閉じる (close_if_idle。サーバーの背景のタスクが呼ぶ)。4K の H.265 を解き続けるのは重いため。
- JPEG にするのは、新しいコマが届いたときに 1 回だけ。見ている端末が何台でも作り直さない。
- コマの番号 (seq) は、配る側で数える。つなぎ直しても戻らないので、PWA は「前と同じ番号なら
  検出しない」だけで、同じ 1 コマを何度も検出しない (誤った「続けて見つけた」を防ぐ)。
- URL にはパスワードが入るので、ログには mask_url() を通した name だけを出す。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

import cv2

from poopcam.camera import FrameSnapshot

logger = logging.getLogger(__name__)

# 最後の要求から、この秒数のあいだ要求がなければ、カメラを閉じる。
# PWA の検出の間隔は最大 60 秒なので、最大にしても閉じたり開いたりしないよう余裕を見る
IDLE_CLOSE_SEC = 90.0
# 届いてからこの秒数を超えたコマは配らない (カメラにつながっていない)。RtspCamera.read() と同じ
STALE_AFTER_SEC = 15.0


class PeekableCamera(Protocol):
    def peek(self) -> FrameSnapshot | None: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class EncodedFrame:
    jpeg: bytes
    seq: int         # 配る側で数えた通し番号 (1 から。つなぎ直しても戻らない)
    age_sec: float   # コマが届いてからの秒数


class FrameUnavailable(Exception):
    """配れるコマがない。reason は starting (まだ届いていない) か stale (古すぎる)。"""

    def __init__(self, reason: Literal["starting", "stale"], message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass
class _Encoded:
    key: tuple[int, int]  # (何回目の接続か, その接続でのコマの番号)
    seq: int
    jpeg: bytes
    captured_at: float


class FrameRelay:
    """カメラを、要求がある間だけ開き、最新のコマを JPEG にして配る。

    open_camera は呼ぶたびに新しいカメラ (RtspCamera など。読むスレッドが動き出すもの) を返す。
    clock はカメラと同じ時計を渡す (コマの古さを、カメラが記録した時刻と比べるため)。
    """

    def __init__(self, open_camera: Callable[[], PeekableCamera], *, name: str = "camera",
                 jpeg_quality: int = 85, idle_close_sec: float = IDLE_CLOSE_SEC,
                 stale_after_sec: float = STALE_AFTER_SEC,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._open_camera = open_camera
        self.name = name
        self._quality = jpeg_quality
        self._idle_close = idle_close_sec
        self._stale_after = stale_after_sec
        self._clock = clock
        self._lock = threading.Lock()         # カメラの開け閉め
        self._encode_lock = threading.Lock()  # JPEG を作るのを 1 回にする
        self._camera: PeekableCamera | None = None
        self._session = 0      # 何回目の接続か
        self._last_request = 0.0
        self._seq = 0
        self._encoded: _Encoded | None = None

    @property
    def is_open(self) -> bool:
        return self._camera is not None

    def frame(self) -> EncodedFrame:
        """最新のコマを JPEG で返す。カメラを閉じていれば開く。配れなければ FrameUnavailable。"""
        with self._lock:
            now = self._clock()
            self._last_request = now
            if self._camera is None:
                logger.info("映像を見ている人がいるので、カメラを読み始めます: %s", self.name)
                self._camera = self._open_camera()
                self._session += 1
            camera, session = self._camera, self._session
        snap = camera.peek()
        if snap is None:
            raise FrameUnavailable(
                "starting", "カメラの映像がまだ届いていません (つないでいるところです)")
        age = max(0.0, now - snap.captured_at)
        if age > self._stale_after:
            raise FrameUnavailable(
                "stale", f"カメラの映像が {age:.0f} 秒届いていません (カメラにつながっていません)")
        with self._encode_lock:
            cached = self._encoded
            # 同時に来た要求が、先に新しいコマを JPEG にしていたら、それを返す (番号を戻さない)
            if cached is None or cached.key[0] != session or cached.key[1] < snap.seq:
                ok, buf = cv2.imencode(".jpg", snap.frame,
                                       [cv2.IMWRITE_JPEG_QUALITY, self._quality])
                if not ok:
                    raise RuntimeError("コマを JPEG にできませんでした")
                self._seq += 1
                cached = _Encoded((session, snap.seq), self._seq, buf.tobytes(), snap.captured_at)
                self._encoded = cached
        return EncodedFrame(cached.jpeg, cached.seq, max(0.0, now - cached.captured_at))

    def close_if_idle(self) -> bool:
        """最後の要求から idle_close_sec たっていれば、カメラを閉じる。閉じたら True。"""
        with self._lock:
            if self._camera is None or self._clock() - self._last_request < self._idle_close:
                return False
            camera, self._camera = self._camera, None
            session = self._session
        logger.info("映像の要求が %.0f 秒なかったので、カメラを閉じます: %s",
                    self._idle_close, self.name)
        self._close(camera, session)
        return True

    def close(self) -> None:
        with self._lock:
            camera, self._camera = self._camera, None
            session = self._session
        if camera is not None:
            self._close(camera, session)

    def _close(self, camera: PeekableCamera, session: int) -> None:
        camera.close()
        with self._encode_lock:
            # 1 コマ分 (4K で約 1MB) を手放す。閉じている間に開き直していれば、そちらのは残す
            if self._encoded is not None and self._encoded.key[0] == session:
                self._encoded = None
