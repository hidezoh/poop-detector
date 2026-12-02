"""config.py のテスト (RTSP・検出範囲・タイル分割・モデルの更新の設定)。"""

from pathlib import Path

import pytest
from pydantic import ValidationError

from poopcam.config import Settings
from poopcam.detector import Detector
from poopcam.model_manifest import DEFAULT_MANIFEST_URL

ROOT = Path(__file__).resolve().parents[1]


def settings(**kwargs) -> Settings:
    return Settings(_env_file=None, **kwargs)


def test_defaults_do_not_enable_tiling_or_rtsp():
    s = settings()
    assert s.detect_roi is None
    assert (s.detect_tile_cols, s.detect_tile_rows) == (1, 1)
    assert s.rtsp_url is None
    assert s.camera_backend == "opencv"


def test_roi_is_read_from_a_json_environment_variable(monkeypatch):
    monkeypatch.setenv("DETECT_ROI", "[0.17, 0.0, 0.98, 0.93]")
    monkeypatch.setenv("DETECT_TILE_COLS", "3")
    monkeypatch.setenv("DETECT_TILE_ROWS", "2")
    s = settings()
    assert s.detect_roi == [0.17, 0.0, 0.98, 0.93]
    assert (s.detect_tile_cols, s.detect_tile_rows) == (3, 2)


@pytest.mark.parametrize("roi", [
    [0.1, 0.1, 0.9],              # 3 つしかない
    [0.1, 0.1, 0.9, 0.9, 1.0],    # 5 つある
    [0.9, 0.0, 0.1, 1.0],         # 左 > 右
    [0.0, 0.5, 1.0, 0.5],         # 上 = 下
    [-0.1, 0.0, 1.0, 1.0],        # はみ出し
    [0.0, 0.0, 1.0, 1.5],
])
def test_invalid_roi_is_rejected(roi):
    with pytest.raises(ValidationError, match="DETECT_ROI"):
        settings(detect_roi=roi)


@pytest.mark.parametrize("field,value", [
    ("detect_tile_cols", 0), ("detect_tile_rows", 7), ("detect_tile_overlap", 0.9),
])
def test_tile_settings_are_bounded(field, value):
    with pytest.raises(ValidationError):
        settings(**{field: value})


def test_empty_rtsp_url_means_unset(monkeypatch):
    monkeypatch.setenv("RTSP_URL", "")
    assert settings().rtsp_url is None


def test_rtsp_url_is_secret():
    url = "rtsp://user:s3cret@192.168.0.10:554/stream1"
    s = settings(camera_backend="rtsp", rtsp_url=url)
    assert s.rtsp_url.get_secret_value() == url
    assert "s3cret" not in repr(s) and "s3cret" not in str(s)


# --- モデルの更新 (#39) と、勧める設定 (#22) ---


def test_defaults_keep_the_previous_behavior():
    # 今 .env を使っている人 (書いていない項目は既定になる) の動作を変えない
    s = settings()
    assert s.model_update == "off"
    assert s.model_path == Path("src/poopcam/models/yolov8n.onnx")
    assert s.target_classes == ["dog"]
    assert s.model_update_interval_sec == 86400
    assert s.model_manifest_url == DEFAULT_MANIFEST_URL


@pytest.mark.parametrize("field,value", [
    ("model_update", "on"),
    ("model_update_interval_sec", 10),           # 一覧ファイルを取りに行きすぎない
    ("model_manifest_url", "file:///etc/passwd"),
    ("model_manifest_url", "models/latest.json"),
])
def test_invalid_model_update_settings_are_rejected(field, value):
    with pytest.raises(ValidationError):
        settings(**{field: value})


def test_env_example_recommends_auto_update_with_the_bundled_poop_model():
    s = Settings(_env_file=ROOT / ".env.example")
    assert s.model_update == "auto"
    assert s.target_classes == ["Poop"]
    assert s.model_manifest_url == DEFAULT_MANIFEST_URL
    # 同梱のモデルがあり、勧めるクラスがある (取得できるまでと、取得できないときに使う)
    detector = Detector.from_model_path(ROOT / s.model_path, target_classes=s.target_classes)
    assert "Poop" in detector.class_names
