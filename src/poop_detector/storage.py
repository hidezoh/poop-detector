"""検出画像の保存。ローカルに保存し、設定があれば S3 にもアップロードして署名付き URL を返す。"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from poop_detector.config import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SavedImage:
    path: Path
    url: str | None = None


class ImageStorage:
    def __init__(self, base_dir: Path, max_files: int = 500, s3_bucket: str | None = None,
                 s3_prefix: str = "poop-detector/", url_expires_sec: int = 86400,
                 aws_region: str = "ap-northeast-1") -> None:
        self.base_dir = Path(base_dir)
        self.max_files = max_files
        self.s3_bucket = s3_bucket or None
        self.s3_prefix = s3_prefix
        self.url_expires_sec = url_expires_sec
        self._s3 = None
        if self.s3_bucket:
            import boto3  # pip install -e ".[s3]"

            self._s3 = boto3.client("s3", region_name=aws_region)

    @classmethod
    def from_settings(cls, s: Settings) -> ImageStorage:
        return cls(s.storage_dir, s.storage_max_files, s.s3_bucket, s.s3_prefix,
                   s.s3_url_expires_sec, s.aws_region)

    def save(self, image: np.ndarray, label: str, now: datetime | None = None) -> SavedImage:
        now = now or datetime.now()
        day_dir = self.base_dir / now.strftime("%Y-%m-%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        path = day_dir / f"{now.strftime('%H%M%S_%f')}_{label}.jpg"
        if not cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, 85]):
            raise OSError(f"画像の保存に失敗: {path}")
        self._cleanup()
        url = self._upload(path) if self._s3 else None
        return SavedImage(path, url)

    def _upload(self, path: Path) -> str | None:
        key = f"{self.s3_prefix}{path.parent.name}/{path.name}"
        try:
            self._s3.upload_file(str(path), self.s3_bucket, key,
                                 ExtraArgs={"ContentType": "image/jpeg"})
            return self._s3.generate_presigned_url(
                "get_object", Params={"Bucket": self.s3_bucket, "Key": key},
                ExpiresIn=self.url_expires_sec,
            )
        except Exception:
            logger.exception("S3 へのアップロードに失敗 (ローカル保存のみ)")
            return None

    def _cleanup(self) -> None:
        """古い画像から消して max_files 枚以内に保つ (SD カードの容量対策)。"""
        files = sorted(self.base_dir.glob("*/*.jpg"))
        for old in files[: max(0, len(files) - self.max_files)]:
            old.unlink(missing_ok=True)
        for d in self.base_dir.iterdir():
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
