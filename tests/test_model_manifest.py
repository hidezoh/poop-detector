"""一覧ファイル (models/latest.json) を読む処理と、モデルの取得のテスト。

取得は偽のセッションで行う (実際の GitHub には取りに行かない)。
"""

import copy
import hashlib
import json
from pathlib import Path

import pytest
import requests

from poopcam.model_manifest import (
    DEFAULT_MANIFEST_URL,
    MAX_MODEL_BYTES,
    RELEASES_URL_PREFIX,
    DownloadError,
    ManifestError,
    UnsupportedSchemaError,
    check_model_url,
    download,
    load_manifest,
    parse_manifest,
)
from tests.fake_http import FakeResponse, FakeSession

ROOT = Path(__file__).resolve().parents[1]
LATEST = ROOT / "models" / "latest.json"
REQUIRED = ["schema", "name", "version", "label", "url", "sha256", "size", "names",
            "target_classes"]

VALID = {
    "schema": 1,
    "name": "poop-test",
    "version": 2,
    "label": "試験用",
    "url": RELEASES_URL_PREFIX + "poop-test-v2/poop-test.onnx",
    "sha256": "0" * 64,
    "size": 1234,
    "names": ["Home", "Poop"],
    "target_classes": ["Poop"],
    "recommended": {"tiles": "4x2"},
}


def with_(**changes):
    data = copy.deepcopy(VALID)
    for key, value in changes.items():
        if value is ...:
            data.pop(key)
        else:
            data[key] = value
    return data


# --- リポジトリの一覧ファイル ---


def test_repo_latest_json_has_required_fields():
    data = json.loads(LATEST.read_text(encoding="utf-8"))
    missing = [k for k in REQUIRED if k not in data]
    assert not missing, f"必須の項目がありません: {missing}"


def test_repo_latest_json_is_valid():
    m = load_manifest(LATEST)
    assert len(m.sha256) == 64 and int(m.sha256, 16) >= 0
    assert m.url.startswith("https://")
    assert m.url.startswith(RELEASES_URL_PREFIX)
    # Release のタグは <name>-v<version>、ファイルは <name>.onnx (docs/publish-model.md の手順)
    assert m.url == f"{RELEASES_URL_PREFIX}{m.name}-v{m.version}/{m.name}.onnx"
    assert set(m.target_classes) <= set(m.names)


def test_repo_latest_json_points_to_published_v1():
    # 今の「最新」は poop-overhead v1 (公開版の PWA の既定のモデル。docs/decisions.md の 11)
    m = load_manifest(LATEST)
    assert (m.name, m.version) == ("poop-overhead", 1)
    assert m.sha256 == "1dff294f35c97038045c41cd033d449bac20258c53ffbabbf7d9c5a1b80f18a5"
    assert m.names == ("Home", "Poop")


def test_default_manifest_url_points_to_repo_file_on_main():
    assert DEFAULT_MANIFEST_URL.endswith("/hidezoh/poopcam/main/models/latest.json")
    assert DEFAULT_MANIFEST_URL.startswith("https://raw.githubusercontent.com/")


# --- 書式の確認 ---


def test_parse_valid_manifest():
    m = parse_manifest(VALID)
    assert m.name == "poop-test" and m.version == 2 and m.label == "試験用"
    assert m.names == ("Home", "Poop") and m.target_classes == ("Poop",)
    assert m.recommended == {"tiles": "4x2"}


def test_recommended_is_optional_and_unknown_keys_are_ignored():
    m = parse_manifest(with_(recommended=..., notes="あとで足す項目"))
    assert m.recommended == {}


def test_unknown_schema_is_refused():
    with pytest.raises(UnsupportedSchemaError):
        parse_manifest(with_(schema=2))


@pytest.mark.parametrize("data", [
    [],
    with_(schema=...),
    with_(schema="1"),
    with_(schema=True),
    *[with_(**{k: ...}) for k in REQUIRED if k != "schema"],
    with_(name="Poop Overhead"),
    with_(name="../poop"),
    with_(version=0),
    with_(version=True),
    with_(version="1"),
    with_(label="  "),
    with_(sha256="1DFF" + "0" * 60),
    with_(sha256="0" * 63),
    with_(size=0),
    with_(size=MAX_MODEL_BYTES + 1),
    with_(names=[]),
    with_(names=["Poop", "Poop"]),
    with_(names="Poop"),
    with_(target_classes=["dog"]),
    with_(target_classes=[]),
    with_(recommended=["4x2"]),
    with_(recommended={"tiles": "4 x 2"}),
], ids=lambda d: json.dumps(d, ensure_ascii=False)[:60])
def test_invalid_manifest_is_refused(data):
    with pytest.raises(ManifestError):
        parse_manifest(data)


@pytest.mark.parametrize("url", [
    "http://github.com/hidezoh/poopcam/releases/download/poop-test-v2/poop-test.onnx",
    "https://github.com/someone/poopcam/releases/download/poop-test-v2/poop-test.onnx",
    "https://github.com/hidezoh/poopcam-fork/releases/download/v1/poop.onnx",
    "https://example.com/hidezoh/poopcam/releases/download/v1/poop.onnx",
    "https://github.com/hidezoh/poopcam/releases/download/../../../someone/x/v1/poop.onnx",
    "https://github.com/hidezoh/poopcam/releases/download/v1/%2e%2e/poop.onnx",
    "https://github.com/hidezoh/poopcam/releases/download/v1/poop.onnx?x=1",
    "https://github.com/hidezoh/poopcam/releases/download/v1//poop.onnx",
    "https://github.com/hidezoh/poopcam/releases/download/v1/poop.pt",
])
def test_url_outside_repo_releases_is_refused(url):
    with pytest.raises(ManifestError):
        parse_manifest(with_(url=url))


def test_url_prefix_can_be_replaced_for_local_tests():
    url = "http://127.0.0.1:8000/models/poop-test.onnx"
    with pytest.raises(ManifestError):
        parse_manifest(with_(url=url))
    m = parse_manifest(with_(url=url), url_prefix="http://127.0.0.1:8000/")
    assert m.url == url
    check_model_url(url, "http://127.0.0.1:8000/")


def test_load_manifest_reports_broken_json(tmp_path):
    p = tmp_path / "latest.json"
    p.write_text("{", encoding="utf-8")
    with pytest.raises(ManifestError):
        load_manifest(p)
    with pytest.raises(ManifestError):
        load_manifest(tmp_path / "none.json")


# --- 取得 ---


BODY = b"onnx-model-bytes"
DIGEST = hashlib.sha256(BODY).hexdigest()
URL = RELEASES_URL_PREFIX + "poop-test-v2/poop-test.onnx"


def test_download_writes_file_after_checking_hash_and_size(tmp_path):
    dest = tmp_path / "model.onnx"
    s = FakeSession(FakeResponse(BODY))
    download(URL, dest, DIGEST, size=len(BODY), session=s, retries=1)
    assert dest.read_bytes() == BODY
    assert s.calls == [{"url": URL, "stream": True, "timeout": 120.0}]
    assert not (tmp_path / "model.onnx.part").exists()


def test_download_retries_after_broken_connection(tmp_path, caplog):
    dest = tmp_path / "model.onnx"
    s = FakeSession(
        requests.ConnectionError("切れた"),
        FakeResponse(BODY[:5], error=requests.exceptions.ChunkedEncodingError("途中で切れた")),
        FakeResponse(BODY[:5]),  # 途中までで終わった (大きさが違う)
        FakeResponse(BODY),
    )
    download(URL, dest, DIGEST, size=len(BODY), session=s, retries=4)
    assert dest.read_bytes() == BODY
    assert len(s.calls) == 4
    reasons = [r.getMessage() for r in caplog.records]
    assert "通信エラー" in reasons[0] and "通信エラー" in reasons[1]
    assert "大きさが違います" in reasons[2]


def test_download_with_wrong_hash_keeps_old_file_and_leaves_no_part(tmp_path):
    dest = tmp_path / "model.onnx"
    dest.write_bytes(b"old")
    s = FakeSession(*[FakeResponse(b"x" * len(BODY)) for _ in range(3)])
    with pytest.raises(DownloadError) as e:
        download(URL, dest, DIGEST, size=len(BODY), session=s, retries=3)
    assert e.value.content_mismatch  # 取り直しても同じ (呼ぶ側は、同じ版を取得し直さない)
    assert len(s.calls) == 3
    assert dest.read_bytes() == b"old"
    assert not (tmp_path / "model.onnx.part").exists()


def test_download_http_error_is_retried_then_refused(tmp_path):
    s = FakeSession(FakeResponse(status_code=404), FakeResponse(status_code=404))
    with pytest.raises(DownloadError) as e:
        download(URL, tmp_path / "model.onnx", DIGEST, session=s, retries=2)
    assert not e.value.content_mismatch  # 通信の失敗は、あとで取り直せる
    assert not (tmp_path / "model.onnx").exists()


def test_download_stops_without_retry_when_too_large(tmp_path):
    s = FakeSession(FakeResponse(BODY + b"extra"), FakeResponse(BODY))
    with pytest.raises(DownloadError, match="大きすぎます") as e:
        download(URL, tmp_path / "model.onnx", DIGEST, size=len(BODY), session=s, retries=4)
    assert e.value.content_mismatch
    assert len(s.calls) == 1
    assert list(tmp_path.iterdir()) == []
