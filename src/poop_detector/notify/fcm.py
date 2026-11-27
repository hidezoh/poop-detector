"""Firebase Cloud Messaging (HTTP v1 API) によるプッシュ通知。

旧 API (サーバーキー FCM_SERVER_KEY) は 2024 年に廃止されたため、サービスアカウントで
OAuth2 アクセストークンを取得して v1 API を呼ぶ。

https://firebase.google.com/docs/cloud-messaging/send-message
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests

from poop_detector.notify import Notification

SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
SEND_URL = "https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"


def service_account_token_provider(path: Path) -> Callable[[], str]:
    """サービスアカウント JSON からアクセストークンを返す関数を作る (期限切れなら更新)。"""
    import google.auth.transport.requests
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_file(str(path), scopes=[SCOPE])

    def provider() -> str:
        if not creds.valid:
            creds.refresh(google.auth.transport.requests.Request())
        return creds.token

    return provider


class FcmNotifier:
    name = "fcm"

    def __init__(self, project_id: str, token_provider: Callable[[], str],
                 device_tokens: list[str] | None = None, topic: str | None = None,
                 session: requests.Session | None = None, timeout: float = 10.0) -> None:
        if not device_tokens and not topic:
            raise ValueError("device_tokens か topic のどちらかが必要です")
        self.url = SEND_URL.format(project_id=project_id)
        self.token_provider = token_provider
        self.device_tokens = device_tokens or []
        self.topic = topic or None
        self.session = session or requests.Session()
        self.timeout = timeout

    def build_message(self, n: Notification, *, token: str | None = None,
                      topic: str | None = None) -> dict[str, Any]:
        message: dict[str, Any] = {
            "notification": {"title": n.title, "body": n.message},
            "data": {"type": "poop_detected"},
            "android": {"priority": "high"},
        }
        if n.image_url:
            message["notification"]["image"] = n.image_url
            message["data"]["image_url"] = n.image_url
        if token:
            message["token"] = token
        else:
            message["topic"] = topic
        return {"message": message}

    def send(self, notification: Notification) -> None:
        headers = {"Authorization": f"Bearer {self.token_provider()}"}
        bodies = [self.build_message(notification, token=t) for t in self.device_tokens]
        if self.topic:
            bodies.append(self.build_message(notification, topic=self.topic))
        errors: list[str] = []
        for body in bodies:
            resp = self.session.post(self.url, json=body, headers=headers, timeout=self.timeout)
            if resp.status_code >= 400:
                errors.append(f"{resp.status_code}: {resp.text}")
        if errors:
            raise RuntimeError(f"FCM 送信失敗 {len(errors)}/{len(bodies)} 件: {errors}")
