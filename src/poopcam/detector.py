"""YOLOv8 (ONNX Runtime) による物体検出。

- ultralytics (PyTorch) をラズパイに入れずに済むよう、推論は ONNX Runtime + numpy だけで行う。
- 初期状態は COCO 学習済みの yolov8n.onnx を使い、"dog" クラスで代用する。
- カスタムモデル (例: "poop" クラス) に差し替える場合は MODEL_PATH と TARGET_CLASSES を変えるだけ。
  クラス名は ultralytics がエクスポート時に埋め込むメタデータ (names) から自動で読む。

YOLOv8 の ONNX 出力は (1, 4 + クラス数, アンカー数) で、先頭 4 つは入力画像座標の (cx, cy, w, h)。
"""

from __future__ import annotations

import ast
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np

logger = logging.getLogger(__name__)

COCO_CLASSES: list[str] = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog",
    "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella",
    "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite",
    "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle",
    "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange",
    "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant",
    "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard", "cell phone",
    "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase", "scissors",
    "teddy bear", "hair drier", "toothbrush",
]


@dataclass(frozen=True)
class Detection:
    label: str
    confidence: float
    box: tuple[int, int, int, int]  # 元画像座標の (x1, y1, x2, y2)


@dataclass(frozen=True)
class LetterboxInfo:
    scale: float
    pad_x: float
    pad_y: float


def letterbox(image: np.ndarray, size: int) -> tuple[np.ndarray, LetterboxInfo]:
    """アスペクト比を保って size x size に縮小し、余白をグレー (114) で埋める。"""
    h, w = image.shape[:2]
    scale = min(size / h, size / w)
    new_w, new_h = round(w * scale), round(h * scale)
    resized = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    pad_x, pad_y = (size - new_w) / 2, (size - new_h) / 2
    top, left = int(round(pad_y - 0.1)), int(round(pad_x - 0.1))
    canvas[top:top + new_h, left:left + new_w] = resized
    return canvas, LetterboxInfo(scale, left, top)


def nms(boxes: np.ndarray, scores: np.ndarray, iou_threshold: float) -> list[int]:
    """numpy による Non-Maximum Suppression。boxes は (N, 4) の x1y1x2y2。"""
    order = scores.argsort()[::-1]
    areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        rest = order[1:]
        xx1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        yy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        yy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
        iou = inter / (areas[i] + areas[rest] - inter + 1e-9)
        order = rest[iou <= iou_threshold]
    return keep


# タイルの結果をまとめるとき、確信度の高い枠に、面積のこの割合より多くが含まれる枠は消す
CONTAINED_THRESHOLD = 0.7


def suppress_contained(dets: list[Detection],
                       threshold: float = CONTAINED_THRESHOLD) -> list[Detection]:
    """確信度の高い順に見て、面積の threshold より多くが、先に残した枠に含まれる枠を消す。

    タイルの境目で切れた大きなフンは、タイルごとに一部分だけを見つけた小さな枠になる。大きさの
    違う枠どうしは IoU (nms) が小さく消えないので、小さい方の面積に対する重なりで比べる。
    """
    def area(b: tuple[int, int, int, int]) -> int:
        return (b[2] - b[0]) * (b[3] - b[1])

    keep: list[Detection] = []
    for d in sorted(dets, key=lambda d: d.confidence, reverse=True):
        a = d.box
        inside = False
        for k in keep:
            b = k.box
            inter = (max(0, min(a[2], b[2]) - max(a[0], b[0]))
                     * max(0, min(a[3], b[3]) - max(a[1], b[1])))
            if inter / max(min(area(a), area(b)), 1e-9) > threshold:
                inside = True
                break
        if not inside:
            keep.append(d)
    return keep


def _read_class_names(session: Any) -> list[str] | None:
    """ultralytics がエクスポートした ONNX のメタデータからクラス名を読む。"""
    try:
        meta = session.get_modelmeta().custom_metadata_map
        names = ast.literal_eval(meta["names"])  # "{0: 'poop', ...}" 形式
        return [names[i] for i in sorted(names)]
    except Exception:
        return None


class Detector:
    def __init__(
        self,
        session: Any,
        class_names: list[str] | None = None,
        target_classes: list[str] | None = None,
        confidence_threshold: float = 0.5,
        iou_threshold: float = 0.45,
        input_size: int = 640,
    ) -> None:
        self.session = session
        self.input_name = session.get_inputs()[0].name
        self.class_names = class_names or _read_class_names(session) or COCO_CLASSES
        self.target_classes = set(target_classes) if target_classes else None
        unknown = (self.target_classes or set()) - set(self.class_names)
        if unknown:
            raise ValueError(f"モデルに存在しないクラスが指定されています: {sorted(unknown)}")
        self.confidence_threshold = confidence_threshold
        self.iou_threshold = iou_threshold
        self.input_size = input_size

    @classmethod
    def from_model_path(cls, model_path: Path, num_threads: int = 4, **kwargs: Any) -> Detector:
        import onnxruntime as ort

        if not Path(model_path).exists():
            raise FileNotFoundError(
                f"モデルがありません: {model_path}\n"
                "training/export_onnx.py で yolov8n.onnx を作って配置してください"
            )
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = num_threads
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        session = ort.InferenceSession(
            str(model_path), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        return cls(session, **kwargs)

    def preprocess(self, frame: np.ndarray) -> tuple[np.ndarray, LetterboxInfo]:
        img, info = letterbox(frame, self.input_size)
        img = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        tensor = img.transpose(2, 0, 1)[np.newaxis].astype(np.float32) / 255.0
        return np.ascontiguousarray(tensor), info

    def postprocess(self, output: np.ndarray, info: LetterboxInfo,
                    frame_shape: tuple[int, ...]) -> list[Detection]:
        preds = output[0].T  # (アンカー数, 4 + クラス数)
        boxes_cxcywh, class_scores = preds[:, :4], preds[:, 4:]
        class_ids = class_scores.argmax(axis=1)
        scores = class_scores[np.arange(len(class_ids)), class_ids]

        mask = scores >= self.confidence_threshold
        if self.target_classes is not None:
            target_ids = [i for i, n in enumerate(self.class_names) if n in self.target_classes]
            mask &= np.isin(class_ids, target_ids)
        if not mask.any():
            return []
        boxes_cxcywh, scores, class_ids = boxes_cxcywh[mask], scores[mask], class_ids[mask]

        cx, cy, w, h = boxes_cxcywh.T
        boxes = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], axis=1)
        # letterbox を戻して元画像座標へ
        boxes[:, [0, 2]] = (boxes[:, [0, 2]] - info.pad_x) / info.scale
        boxes[:, [1, 3]] = (boxes[:, [1, 3]] - info.pad_y) / info.scale
        fh, fw = frame_shape[:2]
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, fw)
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, fh)

        results: list[Detection] = []
        # クラスごとに NMS
        for cid in np.unique(class_ids):
            idx = np.where(class_ids == cid)[0]
            for k in nms(boxes[idx], scores[idx], self.iou_threshold):
                j = idx[k]
                x1, y1, x2, y2 = (int(v) for v in boxes[j])
                results.append(Detection(self.class_names[int(cid)], float(scores[j]),
                                         (x1, y1, x2, y2)))
        return sorted(results, key=lambda d: d.confidence, reverse=True)

    def detect(self, frame: np.ndarray) -> list[Detection]:
        tensor, info = self.preprocess(frame)
        output = self.session.run(None, {self.input_name: tensor})[0]
        return self.postprocess(output, info, frame.shape)


def tile_windows(width: int, height: int, cols: int, rows: int,
                 overlap: float = 0.2) -> list[tuple[int, int, int, int]]:
    """width x height を cols x rows のタイルに分ける (x1, y1, x2, y2)。

    隣り合うタイルは、タイルの大きさの overlap の割合だけ重ねる。
    フンがタイルの境目で切れても、隣のタイルに全体が入るようにするため。
    範囲がタイルの数より小さい (数 px しかない) ときも、どのタイルも 1px 以上にする
    (幅 0 の画像を推論に渡すと、letterbox で 0 除算になる)。
    """
    if width < 1 or height < 1:
        raise ValueError(f"大きさが 0 の画像はタイルに分けられません: {width}x{height}")

    def spans(total: int, n: int) -> list[tuple[int, int]]:
        size = total / (1 + (n - 1) * (1 - overlap))
        step = size * (1 - overlap)
        out = []
        for i in range(n):
            start = min(round(i * step), total - 1)
            out.append((start, min(total, max(start + 1, round(i * step + size)))))
        return out

    return [(x1, y1, x2, y2) for y1, y2 in spans(height, rows) for x1, x2 in spans(width, cols)]


def detect_windows(width: int, height: int, cols: int, rows: int, overlap: float = 0.2,
                   full: bool = False) -> list[tuple[int, int, int, int]]:
    """検出に使う範囲 (x1, y1, x2, y2)。タイル (tile_windows) に、full なら範囲全体を最後に足す。

    タイルに分けると、タイルの境目で切れた大きなフン (近くで撮ったもの) を見落とすことがある。
    範囲全体も 1 回推論すれば、小さなフンはタイルで、大きなフンは全体で見つけられる。
    タイルが 1 枚 (分けない) なら、それが範囲全体なので足さない。
    """
    windows = tile_windows(width, height, cols, rows, overlap)
    if full and len(windows) > 1:
        windows.append((0, 0, width, height))
    return windows


class TiledDetector:
    """画像の一部 (roi) を切り出し、タイルに分けて 1 枚ずつ検出する。結果は元の画像の座標で返す。

    高解像度の映像 (4K など) の中の小さなフンは、画像全体を 640px に縮めると数十 px になり、
    学習データの大きさ (中央値 86px) から外れて見つからない。床の部分だけをタイルに分ければ、
    元の解像度に近い大きさでモデルに渡せる。代わりに、推論の回数がタイルの数だけ増える。
    full なら、範囲全体も 1 回推論する (タイルの境目で切れる大きなフンも見つかる。detect_windows)。
    """

    def __init__(self, detector: Detector,
                 roi: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0),
                 cols: int = 1, rows: int = 1, overlap: float = 0.2,
                 full: bool = False) -> None:
        x1, y1, x2, y2 = roi
        if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
            raise ValueError(f"roi は 0 <= 左 < 右 <= 1、0 <= 上 < 下 <= 1 にしてください: {roi}")
        if cols < 1 or rows < 1:
            raise ValueError("タイルの数は 1 以上にしてください")
        if not 0 <= overlap < 1:
            raise ValueError("overlap は 0 以上 1 未満にしてください")
        self.detector = detector
        self.roi = roi
        self.cols = cols
        self.rows = rows
        self.overlap = overlap
        self.full = full

    @property
    def target_classes(self) -> set[str] | None:
        return self.detector.target_classes

    @property
    def class_names(self) -> list[str]:
        return self.detector.class_names

    def detect(self, frame: np.ndarray) -> list[Detection]:
        h, w = frame.shape[:2]
        rx1, ry1 = int(self.roi[0] * w), int(self.roi[1] * h)
        rx2, ry2 = max(rx1 + 1, round(self.roi[2] * w)), max(ry1 + 1, round(self.roi[3] * h))
        region = frame[ry1:ry2, rx1:rx2]
        found: list[Detection] = []
        for tx1, ty1, tx2, ty2 in detect_windows(region.shape[1], region.shape[0], self.cols,
                                                 self.rows, self.overlap, self.full):
            ox, oy = rx1 + tx1, ry1 + ty1  # タイルの左上の、元の画像での位置
            for d in self.detector.detect(region[ty1:ty2, tx1:tx2]):
                b = d.box
                found.append(Detection(d.label, d.confidence,
                                       (b[0] + ox, b[1] + oy, b[2] + ox, b[3] + oy)))
        return self._merge(found)

    def _merge(self, found: list[Detection]) -> list[Detection]:
        """重なったタイル (と範囲全体) で同じものを 2 回見つけたときは、確信度の高い方だけ残す。

        境目で切れて一部分だけを見つけた枠も、それを含む確信度の高い枠があれば消す
        (suppress_contained)。
        """
        merged: list[Detection] = []
        for label in sorted({d.label for d in found}):
            same = [d for d in found if d.label == label]
            boxes = np.array([d.box for d in same], dtype=np.float32)
            scores = np.array([d.confidence for d in same], dtype=np.float32)
            kept = [same[k] for k in nms(boxes, scores, self.detector.iou_threshold)]
            merged.extend(suppress_contained(kept))
        return sorted(merged, key=lambda d: d.confidence, reverse=True)


AnyDetector = Detector | TiledDetector


def draw_detections(frame: np.ndarray, detections: list[Detection]) -> np.ndarray:
    out = frame.copy()
    for d in detections:
        x1, y1, x2, y2 = d.box
        cv2.rectangle(out, (x1, y1), (x2, y2), (0, 0, 255), 2)
        cv2.putText(out, f"{d.label} {d.confidence:.2f}", (x1, max(y1 - 8, 16)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
    return out
