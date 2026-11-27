"""通知モジュールのテスト。HTTP は偽セッションで受け、送信内容を検証する。"""

import pytest

from poop_detector.notify import Notification, send_all
from poop_detector.notify.fcm import SEND_URL, FcmNotifier
from poop_detector.notify.line import BROADCAST_URL, PUSH_URL, LineNotifier


class FakeResponse:
    def __init__(self, status_code=200, text="{}"):
        self.status_code = status_code
        self.text = text


class FakeSession:
    def __init__(self, status_code=200):
        self.calls = []
        self.status_code = status_code

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        return FakeResponse(self.status_code, "error" if self.status_code >= 400 else "{}")


N = Notification("タイトル", "本文", image_url="https://example.com/a.jpg")


def test_line_push_with_image():
    s = FakeSession()
    LineNotifier("tok", to="U123", session=s).send(N)
    call = s.calls[0]
    assert call["url"] == PUSH_URL
    assert call["headers"]["Authorization"] == "Bearer tok"
    assert call["json"]["to"] == "U123"
    msgs = call["json"]["messages"]
    assert msgs[0] == {"type": "text", "text": "タイトル\n本文"}
    assert msgs[1]["type"] == "image"
    assert msgs[1]["originalContentUrl"] == "https://example.com/a.jpg"


def test_line_broadcast_without_to_and_text_only_without_url():
    s = FakeSession()
    LineNotifier("tok", session=s).send(Notification("t", "m"))
    assert s.calls[0]["url"] == BROADCAST_URL
    assert "to" not in s.calls[0]["json"]
    assert len(s.calls[0]["json"]["messages"]) == 1


def test_line_error_raises():
    with pytest.raises(RuntimeError, match="400"):
        LineNotifier("tok", to="U1", session=FakeSession(400)).send(N)


def test_fcm_sends_to_each_token_and_topic():
    s = FakeSession()
    FcmNotifier("proj", lambda: "access", device_tokens=["d1", "d2"], topic="yard",
                session=s).send(N)
    assert [c["url"] for c in s.calls] == [SEND_URL.format(project_id="proj")] * 3
    assert s.calls[0]["headers"]["Authorization"] == "Bearer access"
    msgs = [c["json"]["message"] for c in s.calls]
    assert [m.get("token") for m in msgs] == ["d1", "d2", None]
    assert msgs[2]["topic"] == "yard"
    assert msgs[0]["notification"] == {
        "title": "タイトル", "body": "本文", "image": "https://example.com/a.jpg"
    }


def test_fcm_requires_target():
    with pytest.raises(ValueError):
        FcmNotifier("proj", lambda: "x")


def test_fcm_error_raises():
    with pytest.raises(RuntimeError, match="1/1"):
        FcmNotifier("p", lambda: "x", device_tokens=["d"], session=FakeSession(500)).send(N)


def test_send_all_continues_after_failure():
    ok = FakeSession()
    results = send_all(
        [LineNotifier("t", "U", session=FakeSession(500)),
         FcmNotifier("p", lambda: "x", device_tokens=["d"], session=ok)],
        N,
    )
    assert results == {"line": False, "fcm": True}
    assert len(ok.calls) == 1
