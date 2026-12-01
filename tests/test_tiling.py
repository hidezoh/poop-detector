"""TiledDetector (範囲の切り出し + タイル分割) のテスト。

モデルは使わず、偽の検出器で座標の対応を確かめる。
"""

import numpy as np
import pytest

from poopcam.config import Settings
from poopcam.detector import Detection, Detector, TiledDetector, tile_windows
from poopcam.main import build_detector


class BrightSpotDetector:
    """明るい点の位置を、渡された画像 (タイル) の座標で返す偽の検出器。画像の大きさも記録する。"""

    target_classes = {"Poop"}
    class_names = ["Home", "Poop"]
    iou_threshold = 0.45

    def __init__(self):
        self.seen_shapes = []

    def detect(self, frame):
        self.seen_shapes.append(frame.shape[:2])
        ys, xs = np.where(frame[:, :, 0] > 0)
        if xs.size == 0:
            return []
        return [Detection("Poop", 0.9, (int(xs.min()), int(ys.min()),
                                        int(xs.max()) + 1, int(ys.max()) + 1))]


def frame_with_spot(x: int, y: int, size: int = 10, width: int = 2000, height: int = 1000):
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    frame[y:y + size, x:x + size] = 255
    return frame


def test_tile_windows_cover_the_region_with_overlap():
    windows = tile_windows(1000, 600, cols=2, rows=1, overlap=0.2)
    assert len(windows) == 2
    (ax1, ay1, ax2, ay2), (bx1, by1, bx2, by2) = windows
    assert (ax1, ay1, by1, by2, bx2) == (0, 0, 0, 600, 1000)
    assert ay2 == 600
    # 重なりは、タイルの幅 (約 556) の 2 割 (約 111)
    assert ax2 - bx1 == pytest.approx(0.2 * (ax2 - ax1), abs=2)


def test_tile_windows_single_tile_is_the_whole_region():
    assert tile_windows(640, 480, 1, 1) == [(0, 0, 640, 480)]


def test_tile_windows_grid_order_and_count():
    windows = tile_windows(900, 600, cols=3, rows=2, overlap=0.0)
    assert len(windows) == 6
    assert windows[0] == (0, 0, 300, 300)
    assert windows[2] == (600, 0, 900, 300)   # 同じ段を左から右へ
    assert windows[3] == (0, 300, 300, 600)


@pytest.mark.parametrize("x", [100, 1000, 1500, 1990])
def test_boxes_are_mapped_back_to_the_frame(x):
    stub = BrightSpotDetector()
    tiled = TiledDetector(stub, roi=(0.0, 0.0, 1.0, 1.0), cols=3, rows=2, overlap=0.2)
    result = tiled.detect(frame_with_spot(x, 600))
    assert len(result) == 1                      # 重なったタイルで 2 回見つけても 1 件にまとめる
    assert result[0].box[:2] == (x, 600)
    assert len(stub.seen_shapes) == 6            # タイルの数だけ推論する


def test_roi_crops_before_tiling_and_offsets_boxes():
    stub = BrightSpotDetector()
    tiled = TiledDetector(stub, roi=(0.5, 0.0, 1.0, 0.5), cols=2, rows=1, overlap=0.2)
    frame = frame_with_spot(1500, 200)
    result = tiled.detect(frame)
    assert result[0].box[:2] == (1500, 200)
    # 範囲は幅 1000 x 高さ 500。2 枚のタイルは、どちらも高さ 500
    assert all(h == 500 for h, _ in stub.seen_shapes)
    assert sum(w for _, w in stub.seen_shapes) > 1000   # 重なっている分、足すと範囲より広い


def test_spot_outside_the_roi_is_ignored():
    tiled = TiledDetector(BrightSpotDetector(), roi=(0.5, 0.0, 1.0, 1.0), cols=2, rows=2)
    assert tiled.detect(frame_with_spot(100, 100)) == []


def test_merge_keeps_the_most_confident_duplicate():
    tiled = TiledDetector(BrightSpotDetector(), cols=2, rows=1)
    result = tiled._merge([
        Detection("Poop", 0.4, (10, 10, 50, 50)),       # 同じものを重なったタイルで 2 回見つけた
        Detection("Poop", 0.8, (12, 12, 52, 52)),
        Detection("Poop", 0.6, (500, 500, 540, 540)),   # 離れた別のもの
        Detection("Home", 0.7, (10, 10, 50, 50)),       # 同じ位置でもクラスが違えば別
    ])
    assert [(d.label, d.confidence) for d in result] == [
        ("Poop", 0.8), ("Home", 0.7), ("Poop", 0.6)]


def test_properties_come_from_the_wrapped_detector():
    stub = BrightSpotDetector()
    tiled = TiledDetector(stub)
    assert tiled.target_classes == {"Poop"}
    assert tiled.class_names == ["Home", "Poop"]


@pytest.mark.parametrize("kwargs", [
    {"roi": (0.5, 0.0, 0.5, 1.0)},      # 幅が 0
    {"roi": (0.0, 0.0, 1.2, 1.0)},      # はみ出し
    {"cols": 0},
    {"overlap": 1.0},
])
def test_invalid_arguments_are_rejected(kwargs):
    with pytest.raises(ValueError):
        TiledDetector(BrightSpotDetector(), **kwargs)


def test_build_detector_returns_plain_detector_without_tiling(monkeypatch):
    stub = BrightSpotDetector()
    monkeypatch.setattr(Detector, "from_model_path", classmethod(lambda cls, *a, **k: stub))
    assert build_detector(Settings(_env_file=None)) is stub


def test_build_detector_wraps_when_roi_or_tiles_are_set(monkeypatch):
    stub = BrightSpotDetector()
    monkeypatch.setattr(Detector, "from_model_path", classmethod(lambda cls, *a, **k: stub))
    detector = build_detector(Settings(_env_file=None, detect_roi=[0.1, 0.0, 0.9, 0.9],
                                       detect_tile_cols=3, detect_tile_rows=2))
    assert isinstance(detector, TiledDetector)
    assert detector.detector is stub
    assert (detector.roi, detector.cols, detector.rows) == ((0.1, 0.0, 0.9, 0.9), 3, 2)
    # ROI だけ (タイル 1x1) でも包む
    only_roi = build_detector(Settings(_env_file=None, detect_roi=[0.0, 0.0, 0.5, 0.5]))
    assert isinstance(only_roi, TiledDetector)


@pytest.mark.parametrize("n", [1, 2, 3, 6])
@pytest.mark.parametrize("total", range(1, 12))
def test_tile_windows_never_makes_an_empty_tile(total, n):
    for x1, y1, x2, y2 in tile_windows(total, total, n, n, overlap=0.2):
        assert 0 <= x1 < x2 <= total and 0 <= y1 < y2 <= total


def test_tile_windows_rejects_an_empty_image():
    with pytest.raises(ValueError):
        tile_windows(0, 10, 2, 2)


def test_a_one_pixel_wide_roi_does_not_crash():
    # DETECT_ROI=[0.5, 0, 0.501, 1] と 3 列で、幅 0 のタイルができ、
    # letterbox が 0 除算で止まっていた (Codex の指摘)
    class NonEmpty(BrightSpotDetector):
        def detect(self, frame):
            assert frame.shape[0] > 0 and frame.shape[1] > 0
            return super().detect(frame)

    tiled = TiledDetector(NonEmpty(), roi=(0.5, 0.0, 0.501, 1.0), cols=3, rows=1)
    assert tiled.detect(np.zeros((720, 1280, 3), np.uint8)) == []


@pytest.mark.parametrize("size,grid", [((3840, 2160), (3, 2)), ((3840, 2160), (4, 3)),
                                       ((1920, 1080), (3, 2)), ((1280, 720), (2, 2))])
def test_tile_windows_are_unchanged_for_normal_sizes(size, grid):
    # 1px 以上にする修正で、普通の大きさの分け方は変わらない (作った学習データのタイルと同じ)
    def before(total, n, overlap=0.2):
        tile = total / (1 + (n - 1) * (1 - overlap))
        step = tile * (1 - overlap)
        return [(round(i * step), min(total, round(i * step + tile))) for i in range(n)]

    (w, h), (cols, rows) = size, grid
    expected = [(x1, y1, x2, y2) for y1, y2 in before(h, rows) for x1, x2 in before(w, cols)]
    assert tile_windows(w, h, cols, rows) == expected
