"""config.py のテスト (RTSP・検出範囲・タイル分割の設定)。"""

import pytest
from pydantic import ValidationError

from poopcam.config import Settings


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
