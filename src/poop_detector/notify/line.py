"""LINE への通知。

LINE Notify は 2025-03-31 にサービス終了したため、LINE Messaging API (公式アカウント) の
push / broadcast メッセージを使う。

- 画像メッセージは「公開された HTTPS URL」しか送れない (ファイルの直接アップロード不可)。
  S3 などで URL が用意できたときだけ画像を添付し、なければテキストのみ送る。
- 無料プランは月の送信数に上限があるので、クールダウンを長めに取ること。

https://developers.line.biz/ja/reference/messaging-api/#send-push-message
"""

from __future__ import annotations

from typing import Any

import requests

from poop_detector.notify import Notification

PUSH_URL = "https://api.line.me/v2/bot/message/push"
BROADCAST_URL = "https://api.line.me/v2/bot/message/broadcast"


class LineNotifier:
    name = "line"

    def __init__(self, channel_access_token: str, to: str | None = None,
                 session: requests.Session | None = None, timeout: float = 10.0) -> None:
        self.token = channel_access_token
        self.to = to or None
        self.session = session or requests.Session()
        self.timeout = timeout

    def build_messages(self, n: Notification) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [{"type": "text", "text": f"{n.title}\n{n.message}"}]
        if n.image_url:
            messages.append({
                "type": "image",
                "originalContentUrl": n.image_url,
                "previewImageUrl": n.image_url,
            })
        return messages

    def send(self, notification: Notification) -> None:
        body: dict[str, Any] = {"messages": self.build_messages(notification)}
        if self.to:
            url = PUSH_URL
            body["to"] = self.to
        else:
            url = BROADCAST_URL
        resp = self.session.post(
            url,
            json=body,
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"LINE API error {resp.status_code}: {resp.text}")
