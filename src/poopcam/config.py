"""設定管理。環境変数 (と .env) から Pydantic Settings で読み込む。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from poopcam.model_manifest import DEFAULT_MANIFEST_URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ---- カメラ ----
    camera_backend: Literal["opencv", "picamera2", "rtsp"] = "opencv"
    camera_index: int = 0
    frame_width: int = 1280
    frame_height: int = 720
    # IP カメラ (Tapo など) の RTSP URL。rtsp://ユーザー:パスワード@IP:554/stream1 の形で、
    # パスワードが入るので SecretStr にして、ログや repr に出さない。
    # 設定すると、poopcam-server も、PWA が映像を見ている間だけ読んで配る (GET /api/frame)
    rtsp_url: SecretStr | None = None

    # ---- 検出 ----
    model_path: Path = Path("src/poopcam/models/yolov8n.onnx")
    target_classes: list[str] = Field(default_factory=lambda: ["dog"])
    confidence_threshold: float = Field(0.5, ge=0.0, le=1.0)
    iou_threshold: float = Field(0.45, ge=0.0, le=1.0)
    input_size: int = 640
    num_threads: int = 4
    # 検出する範囲 [左, 上, 右, 下] (画像に対する 0〜1 の割合)。未設定なら画像全体
    detect_roi: list[float] | None = None
    # 範囲をタイルに分けて検出する。小さなフンを見つけやすくなるが、推論がタイルの数だけ増える
    detect_tile_cols: int = Field(1, ge=1, le=6)
    detect_tile_rows: int = Field(1, ge=1, le=6)
    # 隣り合うタイルの重なり (タイルの大きさに対する割合)
    detect_tile_overlap: float = Field(0.2, ge=0.0, le=0.5)
    # タイルに分けるときに、範囲全体も 1 回推論する (推論が 1 回増える)。タイルの境目で切れる
    # 大きなフン (近くで撮ったもの) も見つかる。ブラウザ内検出のタイル分割も同じ
    detect_tile_full: bool = True

    # ---- モデルの更新 (一覧ファイル models/latest.json の版に、再起動せずに切り替える) ----
    # auto: 起動時と MODEL_UPDATE_INTERVAL_SEC ごとに一覧ファイルを確かめ、新しい版を取得して使う
    # off: MODEL_PATH のモデルだけを使う (版を固定する)。
    # 今 .env を使っている人の動作を変えないため、既定は off (.env.example では auto を勧める)
    model_update: Literal["off", "auto"] = "off"
    model_update_interval_sec: float = Field(86400.0, ge=60)
    model_manifest_url: str = DEFAULT_MANIFEST_URL
    # 取得したモデル (<name>-v<version>.onnx) と、その記録 (model-update.json) の置き場所
    model_update_dir: Path = Path("src/poopcam/models")

    # ---- ループ制御 ----
    detection_interval_sec: float = Field(1.0, gt=0)
    cooldown_sec: float = Field(600.0, ge=0)
    # 1 なら、1 回見つけたらすぐ通知する。誤検出が多ければ 2〜3 に上げる
    # (続けて見つけたときだけ通知する)
    min_consecutive_hits: int = Field(1, ge=1)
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
    s3_prefix: str = "poopcam/"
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
    # サーバーにつないだカメラ (RTSP_URL) のコマを、PWA に JPEG で配るときの画質 (1〜100)。
    # 下げると通信量が減る。既定は PWA がサーバーに送るときの画質 (0.85) と同じ
    frame_jpeg_quality: int = Field(85, ge=1, le=100)

    log_level: str = "INFO"

    @field_validator("detect_roi")
    @classmethod
    def _check_roi(cls, v: list[float] | None) -> list[float] | None:
        if v is None:
            return v
        if len(v) != 4:
            raise ValueError("DETECT_ROI は [左, 上, 右, 下] の 4 つの数で指定してください")
        x1, y1, x2, y2 = v
        if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
            raise ValueError("DETECT_ROI は 0 <= 左 < 右 <= 1、0 <= 上 < 下 <= 1 にしてください")
        return v

    @field_validator("model_manifest_url")
    @classmethod
    def _check_manifest_url(cls, v: str) -> str:
        if not v.startswith(("https://", "http://")):
            raise ValueError("MODEL_MANIFEST_URL は https:// (か http://) で始まる URL にします")
        return v

    @field_validator(
        "server_api_token", "line_channel_access_token", "line_to", "fcm_project_id",
        "fcm_service_account_file", "fcm_topic", "s3_bucket", "rtsp_url", mode="before",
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
