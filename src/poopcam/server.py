"""スマホモード用の FastAPI サーバー。

古いスマホのブラウザ (web-camera/ の PWA) からフレームを受け取り、検出して結果を返す。
検出したら pipeline 経由で LINE / FCM に通知する (クールダウンはカメラ ID ごと)。
RTSP_URL を設定すると、サーバーにつないだカメラ (Tapo など) の最新のコマを、JPEG で PWA に配る
(見ている人がいる間だけカメラを読む。relay.FrameRelay)。

エンドポイント:
    GET  /               PWA (web-camera/) を配信。vendor/ の中は ONNX Runtime Web (vendor/ort/)
                         だけを配る
    GET  /vendor/model.json
                         ブラウザ内検出の設定。サーバーが今使っているモデル
                         (名前・版・SHA-256・場所)
    GET  /vendor/models/<名前>-v<版>.onnx
                         サーバーが今使っているモデル (一覧ファイルの、公開した版のとき。
                         トークンは要らない)
    GET  /api/model/local-<SHA-256 の先頭>.onnx
                         サーバーが今使っているモデル (一覧ファイルにない手元のモデルのとき。
                         トークンが要る)
    GET  /api/health     死活確認と、使っているモデル (名前・版・表示名。ファイルのパスは出さない)
    POST /api/detect     multipart の image (JPEG/PNG) を受けて検出結果を返す
    WS   /ws/detect      最初に {"token": ...} を送り、{"ready": true} の後は
                         バイナリで JPEG を送ると 1 枚ごとに JSON で結果を返す
    GET  /api/cameras    サーバーにつないだカメラの一覧 (RTSP_URL がなければ空)
    GET  /api/frame      サーバーにつないだカメラの最新のコマ (JPEG)。ヘッダー X-Frame-Seq は
                         コマの通し番号 (同じコマなら同じ番号)、X-Frame-Age は届いてからの秒数。
                         まだ届いていない・古すぎるときは 503 と {"detail", "reason"}

認証: SERVER_API_TOKEN を設定すると、HTTP は `Authorization: Bearer <token>`、
WebSocket は接続直後の {"token": "<token>"} が必要になる (URL に入れるとログに残るため使わない)。
Cloudflare Tunnel 等で外部公開するなら必ず設定する。

PWA の静的ファイルには、Cloudflare の公開版 (docs/deploy-cloudflare.md) と同じく COOP / COEP などの
ヘッダーを付ける (PWA_HEADERS)。crossOriginIsolated になり、ブラウザ内検出が複数スレッドで動く。

MODEL_UPDATE=auto なら、起動している間、背景のタスク (lifespan で始めて止める) で一覧ファイルを
確かめ、新しいモデルに差し替える (model_update.ModelUpdater.run_async)。

PWA のブラウザ内検出には、サーバーが今使っているモデルを配る (#40。サーバーで検出しても、
ブラウザで検出しても同じモデルになる)。サーバーが差し替えたら、PWA も vendor/model.json を
確かめ直して追いつく。非公開のモデルをトークンなしで配らないため、一覧ファイルの版 (公開済み) の
ときだけ vendor/ で配り、手元のモデル (MODEL_PATH) は api/ の下 (トークンが要る) で配る。
web-camera/vendor/ に置いたモデル (prepare_web.py で作ったもの・以前の vendor/model.onnx) は
配らない。

起動:
    pip install -e ".[server]"
    poopcam-server            # 既定は 127.0.0.1:8000 (Cloudflare Tunnel から接続する)
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import secrets
import threading
from collections.abc import AsyncIterator, Callable, Coroutine, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import cv2
import numpy as np
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from poopcam.camera import LoopingVideoCapture, RtspCamera, mask_url
from poopcam.config import Settings, get_settings
from poopcam.model_manifest import browser_file_name, file_sha256
from poopcam.model_update import ModelInfo, ModelUpdater
from poopcam.pipeline import DetectionPipeline, FrameResult
from poopcam.relay import FrameRelay, FrameUnavailable

logger = logging.getLogger(__name__)

CAMERA_ID_RE = re.compile(r"[^\w\-]+")
WS_AUTH_TIMEOUT_SEC = 10.0
MAX_IMAGE_PIXELS = 4096 * 4096
# トークンなしで使える API。ほかの /api/ は、本文を読む前にトークンを確かめる
PUBLIC_API_PATHS = frozenset({"/api/health"})
# multipart の区切りと camera_id などのフォーム項目の分 (画像そのものの上限は MAX_UPLOAD_BYTES)
MULTIPART_OVERHEAD_BYTES = 64 * 1024
# 映像の要求が途絶えたカメラを閉じるかを、この間隔で確かめる
RELAY_CHECK_SEC = 5.0
# 配るコマは、ブラウザにも途中 (Cloudflare) にも残さない
FRAME_CACHE_CONTROL = "no-store"
# PWA の静的ファイルに付けるヘッダー。
# Cloudflare の公開版 (deploy/cloudflare/_headers) とそろえる (tests/test_deploy_cloudflare.py)
PWA_HEADERS = {
    # COOP / COEP で crossOriginIsolated にすると、ONNX Runtime Web (WebAssembly) が
    # 複数スレッドで動く。PWA は外部のリソースを読まない (ONNX Runtime Web とモデルは
    # vendor/ に置く) ので、COEP で読み込めなくなるものはない
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
    # 使う前に毎回サーバーに確かめさせる (変わっていなければ ETag で 304)。付けないと、
    # ブラウザが推測でしばらくキャッシュし、更新した直後に古い sw.js などが返ることがある。
    # Cloudflare の既定 (public, max-age=0, must-revalidate) と同じ動きになる
    "Cache-Control": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
# 手元のモデル (api/model/) の応答。トークンが要るので、途中 (Cloudflare) には残さない。
# ブラウザには残してよい (ETag の SHA-256 で毎回確かめる)
PRIVATE_MODEL_HEADERS = {
    "Cache-Control": "private, no-cache",
    "X-Content-Type-Options": "nosniff",
}


def sanitize_camera_id(camera_id: str | None) -> str:
    """ファイル名やログに使うので英数字・_・- だけにする。"""
    cleaned = CAMERA_ID_RE.sub("", camera_id or "")[:32]
    return cleaned or "phone"


def bearer_token(authorization: str | None) -> str | None:
    """`Authorization: Bearer <token>` からトークンを取り出す。空なら None。"""
    if not authorization:
        return None
    return authorization.removeprefix("Bearer ").strip() or None


class RequestGuard:
    """multipart の解析より前に、トークンと本文の大きさを確かめる ASGI ミドルウェア。

    FastAPI は依存関係 (トークンの確認) より先に本文を最後まで受け取り、ファイルを一時領域に
    書き出す。エンドポイントの中で確かめるのでは、トークンのない相手にも大きな本文を送らせてしまう。
    - /api/ 以下 (PUBLIC_API_PATHS を除く) は、本文を読む前にトークンを確かめる。
      新しく足した API も、既定でトークンが必要になる
    - Content-Length が上限を超えていれば、本文を読まずに 413 を返す。
      Content-Length がない (chunked) ときは、受け取った量が上限を超えた時点で打ち切る
    """

    def __init__(self, app: ASGIApp, *, max_body_bytes: int,
                 authorized: Callable[[str | None], bool]) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.authorized = authorized

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        path = scope["path"]
        if (path.startswith("/api/") and path not in PUBLIC_API_PATHS
                and not self.authorized(bearer_token(headers.get("authorization")))):
            response = JSONResponse({"detail": "トークンが正しくありません"}, 401)
            await response(scope, receive, send)
            return
        length = headers.get("content-length")
        if length is not None and length.isdigit() and int(length) > self.max_body_bytes:
            await JSONResponse({"detail": "リクエストが大きすぎます"}, 413)(scope, receive, send)
            return

        received = 0

        async def receive_limited() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_bytes:
                    # FastAPI は本文の解析中に出た HTTPException をそのまま返す (413 になる)
                    raise HTTPException(413, "リクエストが大きすぎます")
            return message

        await self.app(scope, receive_limited, send)


class PwaFiles(StaticFiles):
    """PWA (web-camera/) の静的ファイル。vendor/ の中は、ONNX Runtime Web (vendor/ort/) だけを配る。

    モデルは、サーバーが今使っているものをルートで配る (BrowserModel)。vendor/ に置いたモデル
    (prepare_web.py --model で置いた手元のモデル・以前の vendor/model.onnx) を、
    トークンなしで配らない。パスの書き方 (../・大文字と小文字の違い・シンボリックリンク) によらず
    止めるため、パスの文字列ではなく、StaticFiles が見つけたファイルが vendor/ の下かを、
    stat (同じディレクトリか) で比べる。
    """

    def __init__(self, *, directory: Path, **kwargs: Any) -> None:
        super().__init__(directory=directory, **kwargs)
        self.vendor_dir = Path(directory) / "vendor"
        self.ort_dir = self.vendor_dir / "ort"

    def lookup_path(self, path: str) -> tuple[str, os.stat_result | None]:
        full_path, stat_result = super().lookup_path(path)
        if stat_result is not None and self.hidden(full_path):
            return "", None
        return full_path, stat_result

    def hidden(self, full_path: str) -> bool:
        """vendor/ の下で、vendor/ort/ の下ではないファイルか。"""
        try:
            vendor = os.stat(self.vendor_dir)
        except OSError:
            return False
        try:
            ort: os.stat_result | None = os.stat(self.ort_dir)
        except OSError:
            ort = None
        p = Path(full_path)
        for parent in (p, *p.parents):
            try:
                st = os.stat(parent)
            except OSError:
                continue
            if ort is not None and os.path.samestat(st, ort):
                return False
            if os.path.samestat(st, vendor):
                return True
        return False


@dataclass(frozen=True)
class BrowserModel:
    """サーバーが PWA のブラウザ内検出に配る、今使っているモデル (#40)。

    一覧ファイルの版 (公開済み) は vendor/models/ でトークンなしに、手元のモデル (MODEL_PATH。
    非公開のことがある) は api/model/ でトークンを求めて配る。ファイル名は版ごとに変える
    (browser_file_name)。
    """

    info: ModelInfo
    file_name: str

    @classmethod
    def of(cls, info: ModelInfo) -> BrowserModel | None:
        """配れるモデルなら BrowserModel。ファイル・SHA-256・クラス名が分からなければ None。"""
        if info.file is None or info.sha256 is None or not info.names:
            return None
        release = info.source == "release"
        try:
            name = browser_file_name(info.name if release else None,
                                     info.version if release else None, info.sha256)
        except ValueError:
            return None
        return cls(info, name)

    @property
    def public(self) -> bool:
        return self.info.source == "release"

    @property
    def url(self) -> str:
        """vendor/model.json からの相対 URL (ブラウザは model.json の場所から解決する)。"""
        return f"models/{self.file_name}" if self.public else f"../api/model/{self.file_name}"

    def model_json(self, target_classes: list[str]) -> dict[str, Any]:
        """vendor/model.json (prepare_web.py が書くものと同じ形。recommended はない)。

        トークンなしで見えるので、ファイルのパスは出さない。手元のモデルは名前・版・表示名も出さない。
        """
        i = self.info
        return {
            "names": list(i.names),
            "target_classes": target_classes,
            "source": i.source,
            "name": i.name if self.public else None,
            "version": i.version if self.public else None,
            "label": i.label if self.public else None,
            "sha256": i.sha256,
            "url": self.url,
        }


class FileDigests:
    """ファイルの SHA-256 を、大きさ・更新時刻が変わるまで覚える (配るたびに 12MB を読まない)。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[tuple[int, int, int], str]] = {}

    def sha256(self, path: Path) -> str | None:
        try:
            st = path.stat()
        except OSError:
            return None
        key = (st.st_size, st.st_mtime_ns, st.st_ino)
        with self._lock:
            hit = self._cache.get(str(path))
        if hit is not None and hit[0] == key:
            return hit[1]
        try:
            digest = file_sha256(path)
        except OSError:
            return None
        with self._lock:
            self._cache[str(path)] = (key, digest)
        return digest


def model_file_response(model: BrowserModel, request: Request, digests: FileDigests,
                        headers: Mapping[str, str]) -> Response:
    """モデルのファイルを返す。ETag は SHA-256 (同じなら 304)。

    読み込んだあとにファイルが置き換わっていたら、使っているモデルと違うので配らない (404)。
    """
    if digests.sha256(model.info.file) != model.info.sha256:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "サーバーのモデルのファイルが、使っているモデルと違います (再起動してください)")
    etag = f'"{model.info.sha256}"'
    all_headers = {**headers, "ETag": etag}
    if_none_match = request.headers.get("if-none-match")
    if if_none_match is not None and (
            if_none_match.strip() == "*"
            or etag in [t.strip().removeprefix("W/") for t in if_none_match.split(",")]):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=all_headers)
    return FileResponse(model.info.file, media_type="application/octet-stream",
                        headers=all_headers)


class StaticHeaders:
    """PWA の静的ファイルの応答に、ヘッダー (PWA_HEADERS) を足す ASGI ラッパー。

    静的ファイルのマウントにだけかぶせるので、API (/api/、/ws/) の応答には付かない。
    応答がすでに同じ名前のヘッダーを持っていれば、そちらを残す。
    """

    def __init__(self, app: ASGIApp, headers: dict[str, str]) -> None:
        self.app = app
        self.headers = headers

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in self.headers.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


def image_size(data: bytes) -> tuple[int, int] | None:
    """デコードせずに JPEG / PNG のヘッダーから (幅, 高さ) を読む。対応外・壊れていれば None。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24 and data[12:16] == b"IHDR":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if data[:2] != b"\xff\xd8":
        return None
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:  # 詰め物の 0xFF
            i += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # 長さを持たないマーカー
            i += 2
            continue
        length = int.from_bytes(data[i + 2:i + 4], "big")
        # SOF0〜SOF15 (DHT=C4, JPG=C8, DAC=CC を除く) に画像サイズがある
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if i + 9 > len(data):
                return None
            h = int.from_bytes(data[i + 5:i + 7], "big")
            w = int.from_bytes(data[i + 7:i + 9], "big")
            return w, h
        i += 2 + length
    return None


def decode_image(data: bytes) -> np.ndarray:
    if not data:
        raise ValueError("画像が空です")
    # 小さなファイルでも展開すると巨大になる画像 (解凍爆弾) を、デコード前に弾く
    size = image_size(data)
    if size is None:
        raise ValueError("JPEG / PNG を送ってください")
    if size[0] * size[1] > MAX_IMAGE_PIXELS or 0 in size:
        raise ValueError(f"画像の解像度が大きすぎます ({size[0]}x{size[1]})")
    frame = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError("画像をデコードできません (JPEG / PNG を送ってください)")
    return frame


def result_to_json(result: FrameResult, frame: np.ndarray) -> dict[str, Any]:
    h, w = frame.shape[:2]
    return {
        "width": w,
        "height": h,
        "detections": [
            {"label": d.label, "confidence": round(d.confidence, 4), "box": list(d.box)}
            for d in result.detections
        ],
        "notified": sorted(result.notified),
        "inference_ms": round(result.inference_ms, 1),
    }


async def close_idle_camera(relay: FrameRelay, every_sec: float = RELAY_CHECK_SEC) -> None:
    """映像の要求が途絶えたカメラを閉じる (背景のタスク)。"""
    while True:
        await asyncio.sleep(every_sec)
        try:
            await asyncio.to_thread(relay.close_if_idle)
        except Exception as e:  # 止まると、カメラを閉じなくなる。URL が入りうるので型の名前だけ
            logger.error("カメラを閉じる処理で想定外のエラー (%s)", type(e).__name__)


def create_app(settings: Settings, pipeline: DetectionPipeline,
               web_dir: Path | None = None, *, relay: FrameRelay | None = None,
               updater: ModelUpdater | None = None) -> FastAPI:
    """updater: 使っているモデルを /api/health に出す。enabled (MODEL_UPDATE=auto) なら、
    起動している間、一覧ファイルを確かめて、新しいモデルに差し替える。"""
    # 起動している間ずっと動かす背景のタスク。lifespan で始め、終わるときに止める。
    # ほかの背景の処理 (モデルの確認など) も、ここに足す
    background: list[Callable[[], Coroutine[Any, Any, None]]] = []
    if relay is not None:
        background.append(lambda: close_idle_camera(relay))
    if updater is not None and updater.enabled:
        background.append(lambda: updater.run_async(pipeline))

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        tasks = [asyncio.create_task(job()) for job in background]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if relay is not None:
                await asyncio.to_thread(relay.close)

    app = FastAPI(title="poopcam", version="0.1.0", lifespan=lifespan)
    token = settings.server_api_token.get_secret_value() if settings.server_api_token else None
    max_bytes = settings.max_upload_bytes

    def token_ok(given: str | None) -> bool:
        return token is None or (given is not None and secrets.compare_digest(given, token))

    def require_token(authorization: Annotated[str | None, Header()] = None) -> None:
        # 本文を読む前の確認は RequestGuard が行う。ここはエンドポイントごとの明示と二重の確認
        if not token_ok(bearer_token(authorization)):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "トークンが正しくありません")

    app.add_middleware(RequestGuard, max_body_bytes=max_bytes + MULTIPART_OVERHEAD_BYTES,
                       authorized=token_ok)

    async def process(data: bytes, camera_id: str, notify: bool = True) -> dict[str, Any]:
        frame = decode_image(data)
        # 推論・通知は同期処理なので、イベントループを止めないようスレッドで実行
        result = await asyncio.to_thread(pipeline.process, frame, camera_id, notify)
        return result_to_json(result, frame)

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        model = updater.current if updater is not None else ModelInfo("local")
        return {
            "status": "ok",
            "target_classes": sorted(pipeline.detector.target_classes or []),
            "auth_required": token is not None,
            # トークンなしで見えるので、公開したモデルの名前・版・表示名だけ (パスは出さない)
            "model": model.public(),
        }

    @app.get("/api/cameras", dependencies=[Depends(require_token)])
    def cameras() -> dict[str, Any]:
        # トークンが要る (家にカメラがあることを、外に知らせない)。/api/health には出さない
        if relay is None:
            return {"cameras": []}
        return {"cameras": [
            {"id": "server", "label": "サーバーにつないだカメラ", "frame_path": "api/frame"},
        ]}

    @app.get("/api/frame", dependencies=[Depends(require_token)])
    async def frame() -> Response:
        if relay is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND,
                                "サーバーにつないだカメラがありません (RTSP_URL が未設定)")
        try:
            # 4K のコマを JPEG にするのに 10〜30 ms ほどかかる。イベントループを止めないよう
            # スレッドで
            f = await asyncio.to_thread(relay.frame)
        except FrameUnavailable as e:
            return JSONResponse({"detail": e.message, "reason": e.reason},
                                status.HTTP_503_SERVICE_UNAVAILABLE,
                                headers={"Cache-Control": FRAME_CACHE_CONTROL})
        return Response(f.jpeg, media_type="image/jpeg", headers={
            "Cache-Control": FRAME_CACHE_CONTROL,
            "X-Frame-Seq": str(f.seq),
            "X-Frame-Age": f"{f.age_sec:.2f}",
        })

    @app.post("/api/detect", dependencies=[Depends(require_token)])
    async def detect(
        image: Annotated[UploadFile, File(description="JPEG / PNG 画像")],
        camera_id: Annotated[str, Form()] = "phone",
        notify: Annotated[bool, Form(description="false なら検出だけ (デモ用)")] = True,
    ) -> dict[str, Any]:
        data = await image.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise HTTPException(413, "画像が大きすぎます")
        try:
            return await process(data, sanitize_camera_id(camera_id), notify)
        except ValueError as e:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e)) from e

    @app.websocket("/ws/detect")
    async def ws_detect(ws: WebSocket, camera_id: str = "phone") -> None:
        # ブラウザの WebSocket はヘッダーを付けられず、URL に入れるとアクセスログに残るので、
        # 接続直後の最初のテキストメッセージ {"token": "..."} で認証する
        await ws.accept()
        try:
            auth = await asyncio.wait_for(ws.receive_json(), timeout=WS_AUTH_TIMEOUT_SEC)
        except WebSocketDisconnect:
            return
        except Exception:  # タイムアウト・JSON でない・バイナリが来た
            auth = None
        if not isinstance(auth, dict) or not token_ok(auth.get("token") or None):
            await ws.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        cam = sanitize_camera_id(camera_id)
        await ws.send_json({"ready": True, "camera_id": cam})
        logger.info("WebSocket 接続: %s", cam)
        try:
            while True:
                data = await ws.receive_bytes()
                if len(data) > max_bytes:
                    await ws.send_json({"error": "画像が大きすぎます"})
                    continue
                try:
                    await ws.send_json(await process(data, cam))
                except ValueError as e:
                    await ws.send_json({"error": str(e)})
        except WebSocketDisconnect:
            logger.info("WebSocket 切断: %s", cam)

    # PWA は API ルートの後にマウントする (先にマウントすると /api を食ってしまう)
    if web_dir and web_dir.is_dir():
        add_browser_model_routes(app, web_dir, pipeline, updater, require_token)
        app.mount("/", StaticHeaders(PwaFiles(directory=web_dir, html=True), PWA_HEADERS),
                  name="web-camera")
    else:
        logger.warning("PWA のディレクトリがありません: %s (API のみ提供)", web_dir)
    return app


def add_browser_model_routes(app: FastAPI, web_dir: Path, pipeline: DetectionPipeline,
                             updater: ModelUpdater | None,
                             require_token: Callable[..., None]) -> None:
    """PWA のブラウザ内検出に、サーバーが今使っているモデルを配るルート (静的ファイルより先に足す)。

    updater がない (テスト) ときは、配るモデルがない (404)。
    """
    ort_dir = web_dir / "vendor" / "ort"
    digests = FileDigests()

    def current() -> BrowserModel | None:
        return BrowserModel.of(updater.current) if updater is not None else None

    def not_found(detail: str, headers: Mapping[str, str]) -> JSONResponse:
        return JSONResponse({"detail": detail}, status.HTTP_404_NOT_FOUND, headers=dict(headers))

    @app.get("/vendor/model.json")
    def browser_model_json() -> JSONResponse:
        model = current()
        if model is None:
            return not_found("配れるモデルがありません", PWA_HEADERS)
        if not ort_dir.is_dir():
            # ONNX Runtime Web がなければ、ブラウザ内検出はできない
            # (PWA は「AI が見つかりません」を出す)
            return not_found("web-camera/vendor/ort/ がありません (python scripts/prepare_web.py)",
                             PWA_HEADERS)
        targets = sorted(pipeline.detector.target_classes or [])
        return JSONResponse(model.model_json(targets), headers=PWA_HEADERS)

    @app.get("/vendor/models/{file_name}")
    def public_model(file_name: str, request: Request) -> Response:
        model = current()
        if model is None or not model.public or file_name != model.file_name:
            # 前の版 (サーバーが差し替えた) と、手元のモデルは、ここでは配らない
            return not_found("このモデルは配っていません", PWA_HEADERS)
        return model_file_response(model, request, digests, PWA_HEADERS)

    @app.get("/api/model/{file_name}", dependencies=[Depends(require_token)])
    def private_model(file_name: str, request: Request) -> Response:
        model = current()
        if model is None or model.public or file_name != model.file_name:
            return not_found("このモデルは配っていません", PRIVATE_MODEL_HEADERS)
        return model_file_response(model, request, digests, PRIVATE_MODEL_HEADERS)


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_exposure(host: str, settings: Settings) -> None:
    """トークンなしでループバック以外 (LAN・インターネット) に公開しようとしたら止める。"""
    if not is_loopback(host) and settings.server_api_token is None:
        raise SystemExit(
            f"SERVER_HOST={host} で待ち受けるには SERVER_API_TOKEN の設定が必要です。\n"
            "Cloudflare Tunnel を同じマシンで使うなら SERVER_HOST=127.0.0.1 のままにしてください。"
        )


def build_relay(settings: Settings, video: str | None = None) -> FrameRelay | None:
    """RTSP_URL があれば、そのカメラを配る FrameRelay を作る。

    video を渡すと、RTSP のカメラの代わりに録画を繰り返し流す (確かめる用。RTSP_URL は要らない)。
    """
    if video is not None:
        if not Path(video).is_file():
            raise SystemExit(f"録画がありません: {video}")
        return FrameRelay(
            lambda: RtspCamera(video, capture_factory=lambda _u: LoopingVideoCapture(video)),
            name=f"録画 {Path(video).name}", jpeg_quality=settings.frame_jpeg_quality)
    if settings.rtsp_url is None:
        return None
    url = settings.rtsp_url.get_secret_value()
    return FrameRelay(lambda: RtspCamera(url), name=mask_url(url),
                      jpeg_quality=settings.frame_jpeg_quality)


def create_app_from_settings(settings: Settings | None = None, *, dry_run: bool = False,
                             video: str | None = None) -> FastAPI:
    from poopcam.main import build_detector, build_notifiers
    from poopcam.storage import ImageStorage

    s = settings or get_settings()
    # MODEL_UPDATE=auto なら、前に取得したモデル (なければ MODEL_PATH) で動き出し、背景で確かめる
    updater = ModelUpdater(s, build=build_detector)
    pipeline = DetectionPipeline(
        updater.load_initial(),
        [] if dry_run else build_notifiers(s),
        ImageStorage.from_settings(s),
        s.cooldown_sec,
        s.min_consecutive_hits,
        dry_run=dry_run,
        notify_min_interval_sec=s.notify_min_interval_sec,
    )
    if s.server_api_token is None:
        logger.warning("SERVER_API_TOKEN が未設定です。外部公開する場合は必ず設定してください")
    relay = build_relay(s, video)
    if relay is not None:
        logger.info("サーバーにつないだカメラの映像を配ります (見ている人がいる間だけ読む): %s",
                    relay.name)
    return create_app(s, pipeline, s.web_camera_dir, relay=relay, updater=updater)


def cli(argv: list[str] | None = None) -> None:
    import argparse

    import uvicorn

    from poopcam.main import setup_logging

    parser = argparse.ArgumentParser(description="スマホカメラ用の検出サーバー")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true", help="通知を送らない")
    parser.add_argument(
        "--video", help="RTSP のカメラの代わりに、録画を繰り返し流して配る (確かめる用。"
        "GET /api/frame)。RTSP_URL より優先する")
    args = parser.parse_args(argv)

    s = get_settings()
    setup_logging(s)
    host = args.host or s.server_host
    check_exposure(host, s)
    app = create_app_from_settings(s, dry_run=args.dry_run, video=args.video)
    uvicorn.run(app, host=host, port=args.port or s.server_port,
                proxy_headers=True, log_level=s.log_level.lower())


if __name__ == "__main__":
    cli()
