"""通知モジュール。各通知先は Notifier プロトコルを満たす。"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Notification:
    title: str
    message: str
    image_path: Path | None = None  # ローカルに保存した検出画像
    image_url: str | None = None    # 公開 HTTPS URL (S3 など)。LINE の画像添付に必要


class Notifier(Protocol):
    name: str

    def send(self, notification: Notification) -> None:
        """失敗時は例外を投げる。"""


def send_all(notifiers: list[Notifier], notification: Notification) -> dict[str, bool]:
    """全通知先に送る。1 つが失敗しても他は送る。"""
    results: dict[str, bool] = {}
    for n in notifiers:
        try:
            n.send(notification)
            results[n.name] = True
            logger.info("%s に通知しました", n.name)
        except Exception:
            results[n.name] = False
            logger.exception("%s への通知に失敗しました", n.name)
    return results
