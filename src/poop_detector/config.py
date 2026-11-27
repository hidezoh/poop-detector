"""設定管理。環境変数 (と .env) から Pydantic Settings で読み込む。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ---- カメラ ----
    camera_backend: Literal["opencv", "picamera2"] = "opencv"
    camera_index: int = 0
    frame_width: int = 1280
    frame_height: int = 720

    # ---- 検出 ----
    model_path: Path = Path("src/poop_detector/models/yolov8n.onnx")
    target_classes: list[str] = Field(default_factory=lambda: ["dog"])
    confidence_threshold: float = Field(0.5, ge=0.0, le=1.0)
    iou_threshold: float = Field(0.45, ge=0.0, le=1.0)
    input_size: int = 640
    num_threads: int = 4

    # ---- ループ制御 ----
    detection_interval_sec: float = Field(1.0, gt=0)
    cooldown_sec: float = Field(600.0, ge=0)
    min_consecutive_hits: int = Field(3, ge=1)
    # カメラをまたいだ全体の最小通知間隔 (スマホモードで camera_id を変えた連投を防ぐ)
    notify_min_interval_sec: float = Field(60.0, ge=0)

    # ---- LINE Messaging API ----
    line_channel_access_token: SecretStr | None = None
    line_to: str | None = None

    # ---- FCM HTTP v1 ----
    fcm_project_id: str | None = None
    fcm_service_account_file: Path | None = None
    fcm_device_tokens: list[str] = Field(default_factory=list)
    fcm_topic: str | None = None

    # ---- 画像保存 ----
    storage_dir: Path = Path("captures")
    storage_max_files: int = 500
    s3_bucket: str | None = None
    s3_prefix: str = "poop-detector/"
    s3_url_expires_sec: int = 86400
    aws_region: str = "ap-northeast-1"

    # ---- スマホモード (FastAPI サーバー) ----
    # Cloudflare Tunnel は localhost に接続するので既定はループバックのみ。
    # 0.0.0.0 など外から届くアドレスで待ち受けるには SERVER_API_TOKEN が必須
    server_host: str = "127.0.0.1"
    server_port: int = 8000
    # 外部公開 (Cloudflare Tunnel 等) するなら必ず設定する
    server_api_token: SecretStr | None = None
    max_upload_bytes: int = 5 * 1024 * 1024
    web_camera_dir: Path = Path("web-camera")

    log_level: str = "INFO"

    @field_validator(
        "server_api_token", "line_channel_access_token", "line_to", "fcm_project_id",
        "fcm_service_account_file", "fcm_topic", "s3_bucket", mode="before",
    )
    @classmethod
    def _empty_to_none(cls, v: object) -> object:
        """.env の `KEY=` (空) は未設定として扱う。空のトークンが認証を通るのを防ぐ。"""
        if isinstance(v, str) and not v.strip():
            return None
        if isinstance(v, SecretStr) and not v.get_secret_value().strip():
            return None
        return v

    @property
    def line_enabled(self) -> bool:
        token = self.line_channel_access_token
        return bool(token and token.get_secret_value())

    @property
    def fcm_enabled(self) -> bool:
        return bool(
            self.fcm_project_id
            and self.fcm_service_account_file
            and (self.fcm_device_tokens or self.fcm_topic)
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
