"""スマホモード用の FastAPI サーバー。

古いスマホのブラウザ (web-camera/ の PWA) からフレームを受け取り、検出して結果を返す。
検出したら pipeline 経由で LINE / FCM に通知する (クールダウンはカメラ ID ごと)。

エンドポイント:
    GET  /               PWA (web-camera/) を配信
    GET  /api/health     死活確認
    POST /api/detect     multipart の image (JPEG/PNG) を受けて検出結果を返す
    WS   /ws/detect      バイナリで JPEG を送ると、1 枚ごとに JSON で結果を返す

認証: SERVER_API_TOKEN を設定すると、HTTP は `Authorization: Bearer <token>`、
WebSocket は `?token=<token>` が必要になる。Cloudflare Tunnel 等で外部公開するなら必ず設定する。

起動:
    pip install -e ".[server]"
    poop-detector-server            # 既定は 0.0.0.0:8000
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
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
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.staticfiles import StaticFiles

from poop_detector.config import Settings, get_settings
from poop_detector.pipeline import DetectionPipeline, FrameResult

logger = logging.getLogger(__name__)

CAMERA_ID_RE = re.compile(r"[^\w\-]+")


def sanitize_camera_id(camera_id: str | None) -> str:
    """ファイル名やログに使うので英数字・_・- だけにする。"""
    cleaned = CAMERA_ID_RE.sub("", camera_id or "")[:32]
    return cleaned or "phone"


def decode_image(data: bytes) -> np.ndarray:
    if not data:
        raise ValueError("画像が空です")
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


def create_app(settings: Settings, pipeline: DetectionPipeline,
               web_dir: Path | None = None) -> FastAPI:
    app = FastAPI(title="poop-detector", version="0.1.0")
    token = settings.server_api_token.get_secret_value() if settings.server_api_token else None
    max_bytes = settings.max_upload_bytes

    def token_ok(given: str | None) -> bool:
        return token is None or (given is not None and secrets.compare_digest(given, token))

    def require_token(authorization: Annotated[str | None, Header()] = None) -> None:
        given = authorization.removeprefix("Bearer ").strip() if authorization else None
        if not token_ok(given):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "トークンが正しくありません")

    async def process(data: bytes, camera_id: str) -> dict[str, Any]:
        frame = decode_image(data)
        # 推論・通知は同期処理なので、イベントループを止めないようスレッドで実行
        result = await asyncio.to_thread(pipeline.process, frame, camera_id)
        return result_to_json(result, frame)

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "target_classes": sorted(pipeline.detector.target_classes or []),
            "auth_required": token is not None,
        }

    @app.post("/api/detect", dependencies=[Depends(require_token)])
    async def detect(
        image: Annotated[UploadFile, File(description="JPEG / PNG 画像")],
        camera_id: Annotated[str, Form()] = "phone",
    ) -> dict[str, Any]:
        data = await image.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise HTTPException(413, "画像が大きすぎます")
        try:
            return await process(data, sanitize_camera_id(camera_id))
        except ValueError as e:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e)) from e

    @app.websocket("/ws/detect")
    async def ws_detect(ws: WebSocket, camera_id: str = "phone") -> None:
        # ブラウザの WebSocket はヘッダーを付けられないのでクエリでトークンを受ける
        if not token_ok(ws.query_params.get("token")):
            await ws.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        await ws.accept()
        cam = sanitize_camera_id(camera_id)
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
        app.mount("/", StaticFiles(directory=web_dir, html=True), name="web-camera")
    else:
        logger.warning("PWA のディレクトリがありません: %s (API のみ提供)", web_dir)
    return app


def create_app_from_settings(settings: Settings | None = None, *, dry_run: bool = False) -> FastAPI:
    from poop_detector.main import build_detector, build_notifiers
    from poop_detector.storage import ImageStorage

    s = settings or get_settings()
    pipeline = DetectionPipeline(
        build_detector(s),
        [] if dry_run else build_notifiers(s),
        ImageStorage.from_settings(s),
        s.cooldown_sec,
        s.min_consecutive_hits,
        dry_run=dry_run,
    )
    if s.server_api_token is None:
        logger.warning("SERVER_API_TOKEN が未設定です。外部公開する場合は必ず設定してください")
    return create_app(s, pipeline, s.web_camera_dir)


def cli(argv: list[str] | None = None) -> None:
    import argparse

    import uvicorn

    from poop_detector.main import setup_logging

    parser = argparse.ArgumentParser(description="スマホカメラ用の検出サーバー")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true", help="通知を送らない")
    args = parser.parse_args(argv)

    s = get_settings()
    setup_logging(s)
    app = create_app_from_settings(s, dry_run=args.dry_run)
    uvicorn.run(app, host=args.host or s.server_host, port=args.port or s.server_port,
                proxy_headers=True, log_level=s.log_level.lower())


if __name__ == "__main__":
    cli()
