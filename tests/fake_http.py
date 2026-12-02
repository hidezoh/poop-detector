"""取得 (requests.Session.get の stream) を受ける偽のセッション。実際の通信はしない。"""

import requests


class FakeResponse:
    def __init__(self, body=b"", status_code=200, error=None):
        self.body = body
        self.status_code = status_code
        self.error = error  # 途中で切れたときに投げる例外

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")

    def iter_content(self, chunk_size=1):
        for i in range(0, len(self.body), 3):
            yield self.body[i:i + 3]
        if self.error:
            raise self.error


class FakeSession:
    """get が呼ばれるたびに、responses を先頭から 1 つずつ返す (例外なら投げる)。"""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, stream=False, timeout=None):
        self.calls.append({"url": url, "stream": stream, "timeout": timeout})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
