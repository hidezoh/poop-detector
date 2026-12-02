"""scripts/prepare_web.py のテスト。

モデルの取得は偽のセッションで行う (実際の GitHub・jsDelivr には取りに行かない)。
"""

import hashlib
import json
import sys
from pathlib import Path

import pytest

from poopcam.model_manifest import RELEASES_URL_PREFIX, DownloadError, ManifestError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import prepare_web  # noqa: E402

from tests.fake_http import FakeResponse, FakeSession  # noqa: E402

BODY = b"fake-onnx-model"
DIGEST = hashlib.sha256(BODY).hexdigest()
URL = RELEASES_URL_PREFIX + "poop-test-v3/poop-test.onnx"


@pytest.fixture
def manifest(tmp_path):
    p = tmp_path / "latest.json"
    p.write_text(json.dumps({
        "schema": 1,
        "name": "poop-test",
        "version": 3,
        "label": "試験用",
        "url": URL,
        "sha256": DIGEST,
        "size": len(BODY),
        "names": ["Home", "Poop"],
        "target_classes": ["Poop"],
        "recommended": {"tiles": "4x2"},
    }), encoding="utf-8")
    return p


@pytest.fixture
def onnx_names(monkeypatch):
    """ONNX のメタデータから読むクラス名を差し替える (偽のモデルは onnxruntime で開けないため)。"""
    names = {"value": ["Home", "Poop"]}
    monkeypatch.setattr(prepare_web, "class_names", lambda model: names["value"])
    return names


def read_model_json(vendor):
    return json.loads((vendor / "model.json").read_text(encoding="utf-8"))


# 版ごとに変える、モデルの置き場所 (vendor/ からの相対。model.json の url)
RELEASE_FILE = "models/poop-test-v3.onnx"


def files_in(vendor):
    return sorted(str(p.relative_to(vendor)) for p in vendor.rglob("*") if p.is_file())


def old_vendor(tmp_path, *, legacy=False):
    """前の版を置いた vendor/ (legacy なら、以前の置き場所 vendor/model.onnx)。"""
    vendor = tmp_path / "vendor"
    if legacy:
        vendor.mkdir()
        (vendor / "model.onnx").write_bytes(b"old-model")
        (vendor / "model.json").write_text("{}", encoding="utf-8")
    else:
        (vendor / "models").mkdir(parents=True)
        (vendor / "models" / "poop-test-v2.onnx").write_bytes(b"old-model")
        (vendor / "model.json").write_text('{"url": "models/poop-test-v2.onnx"}', encoding="utf-8")
    return vendor


def test_prepare_model_from_manifest(tmp_path, manifest, onnx_names):
    vendor = tmp_path / "vendor"
    s = FakeSession(FakeResponse(BODY))
    info = prepare_web.prepare_model(vendor, manifest_path=manifest, session=s)
    # 版ごとに URL を変える (model.json とモデルの組み合わせがずれないように。#40)
    assert (vendor / RELEASE_FILE).read_bytes() == BODY
    assert [c["url"] for c in s.calls] == [URL]
    # ブラウザが版を見分けるための項目と、画面に出す表示名、モデルの場所も書き出す
    assert read_model_json(vendor) == info == {
        "names": ["Home", "Poop"],
        "target_classes": ["Poop"],
        "source": "release",
        "name": "poop-test",
        "version": 3,
        "label": "試験用",
        "sha256": DIGEST,
        "recommended": {"tiles": "4x2"},
        "url": RELEASE_FILE,
    }
    assert files_in(vendor) == ["model.json", RELEASE_FILE]


def test_same_model_is_not_downloaded_again(tmp_path, manifest, onnx_names):
    vendor = tmp_path / "vendor"
    (vendor / "models").mkdir(parents=True)
    (vendor / RELEASE_FILE).write_bytes(BODY)
    s = FakeSession()
    prepare_web.prepare_model(vendor, manifest_path=manifest, session=s)
    assert s.calls == []
    assert read_model_json(vendor)["version"] == 3


@pytest.mark.parametrize("legacy", [False, True])
def test_previous_version_is_removed(tmp_path, manifest, onnx_names, legacy):
    """前の版 (と、以前の置き場所 vendor/model.onnx) は、新しい版を置いたあとに消す。"""
    vendor = old_vendor(tmp_path, legacy=legacy)
    prepare_web.prepare_model(vendor, manifest_path=manifest,
                              session=FakeSession(FakeResponse(BODY)))
    assert (vendor / RELEASE_FILE).read_bytes() == BODY
    assert read_model_json(vendor)["url"] == RELEASE_FILE
    assert files_in(vendor) == ["model.json", RELEASE_FILE]


@pytest.mark.parametrize("legacy", [False, True])
def test_download_failure_keeps_previous_files(tmp_path, manifest, onnx_names, legacy):
    vendor = old_vendor(tmp_path, legacy=legacy)
    before = {f: (vendor / f).read_bytes() for f in files_in(vendor)}
    s = FakeSession(*[FakeResponse(b"broken-model-xx") for _ in range(4)])
    with pytest.raises(DownloadError):
        prepare_web.prepare_model(vendor, manifest_path=manifest, session=s)
    assert {f: (vendor / f).read_bytes() for f in files_in(vendor)} == before


def test_names_must_match_onnx_metadata(tmp_path, manifest, onnx_names):
    onnx_names["value"] = ["Poop", "Home"]
    vendor = old_vendor(tmp_path)
    before = {f: (vendor / f).read_bytes() for f in files_in(vendor)}
    with pytest.raises(SystemExit, match="names"):
        prepare_web.prepare_model(vendor, manifest_path=manifest,
                                  session=FakeSession(FakeResponse(BODY)))
    # モデルと model.json の組み合わせがずれないように、どちらも前のまま残す
    assert {f: (vendor / f).read_bytes() for f in files_in(vendor)} == before


def test_works_without_onnxruntime(tmp_path, manifest, onnx_names):
    # GitHub Actions などで onnxruntime を入れなくても、一覧ファイルの names で書き出せる
    onnx_names["value"] = None
    vendor = tmp_path / "vendor"
    prepare_web.prepare_model(vendor, manifest_path=manifest,
                              session=FakeSession(FakeResponse(BODY)))
    assert read_model_json(vendor)["names"] == ["Home", "Poop"]


def test_target_can_be_overridden_but_must_exist(tmp_path, manifest, onnx_names):
    vendor = tmp_path / "vendor"
    info = prepare_web.prepare_model(vendor, manifest_path=manifest, target=["Home", "Poop"],
                                     session=FakeSession(FakeResponse(BODY)))
    assert info["target_classes"] == ["Home", "Poop"]
    with pytest.raises(SystemExit, match="dog"):
        prepare_web.prepare_model(tmp_path / "other", manifest_path=manifest, target=["dog"],
                                  session=FakeSession())  # 取得する前に断る


def test_manifest_pointing_elsewhere_is_refused_before_download(tmp_path, manifest):
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["url"] = "https://example.com/poop-test.onnx"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    s = FakeSession()
    with pytest.raises(ManifestError):
        prepare_web.prepare_model(tmp_path / "vendor", manifest_path=manifest, session=s)
    assert s.calls == []


def test_local_model_has_no_name_or_version(tmp_path, onnx_names):
    local = tmp_path / "private-model.onnx"
    local.write_bytes(b"local-model")
    digest = hashlib.sha256(b"local-model").hexdigest()
    vendor = old_vendor(tmp_path)
    info = prepare_web.prepare_model(vendor, model=local, session=FakeSession())
    # 名前のない手元のモデルは、SHA-256 の先頭でファイル名を変える (版ごとに URL が変わる)
    local_file = f"models/local-{digest[:16]}.onnx"
    assert (vendor / local_file).read_bytes() == b"local-model"
    # 手元のモデルは一覧ファイルにないので、名前・版・表示名を持たない。ファイル名やパスも書かない
    assert info == read_model_json(vendor) == {
        "names": ["Home", "Poop"],
        "target_classes": ["Poop"],
        "source": "local",
        "name": None,
        "version": None,
        "label": None,
        "sha256": digest,
        "recommended": None,
        "url": local_file,
    }
    assert "private-model" not in (vendor / "model.json").read_text(encoding="utf-8")
    assert files_in(vendor) == ["model.json", local_file]


def test_local_model_reads_class_names_from_onnx(tmp_path):
    bundled = ROOT / "src" / "poopcam" / "models" / "poop.onnx"
    info = prepare_web.prepare_model(tmp_path / "vendor", model=bundled)
    assert info["names"] == ["Home", "Poop"]
    assert info["sha256"] == hashlib.sha256(bundled.read_bytes()).hexdigest()


def test_fetch_ort_checks_hashes_and_skips_existing(tmp_path, monkeypatch):
    monkeypatch.setattr(prepare_web, "ORT_FILES", {"ort.test.mjs": DIGEST})
    s = FakeSession(FakeResponse(BODY))
    prepare_web.fetch_ort(tmp_path, s)
    assert (tmp_path / "ort" / "ort.test.mjs").read_bytes() == BODY
    assert [c["url"] for c in s.calls] == [prepare_web.ORT_BASE + "ort.test.mjs"]
    prepare_web.fetch_ort(tmp_path, FakeSession())  # 2 回目は取得しない


def test_main_reports_bad_manifest_without_traceback(tmp_path, manifest, monkeypatch):
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["schema"] = 99
    manifest.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(prepare_web, "VENDOR", tmp_path / "vendor")
    monkeypatch.setattr(prepare_web, "ORT_FILES", {})
    monkeypatch.setattr(prepare_web.requests, "Session", FakeSession)
    with pytest.raises(SystemExit, match="知らない書式"):
        prepare_web.main(["--manifest", str(manifest)])
