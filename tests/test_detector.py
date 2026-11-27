"""detector.py のテスト。ONNX モデルは使わず、偽の推論セッションで前処理・後処理を検証する。"""

from types import SimpleNamespace

import numpy as np
import pytest

from poop_detector.detector import COCO_CLASSES, Detector, letterbox, nms

DOG = COCO_CLASSES.index("dog")
CAT = COCO_CLASSES.index("cat")


class FakeSession:
    """YOLOv8 形式 (1, 4 + クラス数, N) の出力を返す偽セッション。"""

    def __init__(self, rows, num_classes=80, names=None):
        out = np.zeros((1, 4 + num_classes, len(rows)), dtype=np.float32)
        for i, (cx, cy, w, h, cid, score) in enumerate(rows):
            out[0, :4, i] = (cx, cy, w, h)
            out[0, 4 + cid, i] = score
        self.output = out
        self.names = names
        self.last_input = None

    def get_inputs(self):
        return [SimpleNamespace(name="images")]

    def get_modelmeta(self):
        meta = {"names": repr(self.names)} if self.names else {}
        return SimpleNamespace(custom_metadata_map=meta)

    def run(self, _outputs, feeds):
        self.last_input = feeds["images"]
        return [self.output]


def test_letterbox_keeps_aspect_and_pads():
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    out, info = letterbox(img, 640)
    assert out.shape == (640, 640, 3)
    assert info.scale == pytest.approx(1.0)
    assert info.pad_x == 0 and info.pad_y == 80


def test_nms_removes_overlaps():
    boxes = np.array([[0, 0, 10, 10], [1, 1, 11, 11], [50, 50, 60, 60]], dtype=np.float32)
    scores = np.array([0.9, 0.8, 0.7])
    assert nms(boxes, scores, 0.5) == [0, 2]


def test_detect_filters_target_and_maps_coords():
    # 640x480 画像 → 640x640 に letterbox (上下 80px の余白)
    session = FakeSession([
        (320, 320, 100, 100, DOG, 0.9),   # 対象
        (322, 322, 100, 100, DOG, 0.8),   # NMS で消える
        (100, 200, 50, 50, CAT, 0.95),    # 対象外クラス
        (500, 500, 40, 40, DOG, 0.3),     # 閾値未満
    ])
    det = Detector(session, target_classes=["dog"], confidence_threshold=0.5)
    frame = np.zeros((480, 640, 3), dtype=np.uint8)

    results = det.detect(frame)

    assert session.last_input.shape == (1, 3, 640, 640)
    assert session.last_input.dtype == np.float32
    assert len(results) == 1
    d = results[0]
    assert d.label == "dog"
    assert d.confidence == pytest.approx(0.9)
    assert d.box == (270, 190, 370, 290)  # y は余白 80 を引く


def test_no_detection_returns_empty():
    det = Detector(FakeSession([(10, 10, 5, 5, DOG, 0.1)]), target_classes=["dog"])
    assert det.detect(np.zeros((640, 640, 3), dtype=np.uint8)) == []


def test_custom_model_class_names_from_metadata():
    session = FakeSession([(320, 320, 60, 60, 0, 0.88)], num_classes=1, names={0: "poop"})
    det = Detector(session, target_classes=["poop"])
    assert det.class_names == ["poop"]
    assert [d.label for d in det.detect(np.zeros((640, 640, 3), dtype=np.uint8))] == ["poop"]


def test_unknown_target_class_raises():
    with pytest.raises(ValueError, match="poop"):
        Detector(FakeSession([]), target_classes=["poop"])  # COCO に poop はない
