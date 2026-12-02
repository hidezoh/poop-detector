"""web-camera/detector.js の後処理が Python 版 (src/poopcam/detector.py) と同じ結果になるかを
確かめるための固定データを作る。detector.py の処理を変えたら、これを再実行して
node --test tests/web/detector.test.mjs で JS 側も合わせる。

    python tests/web/make_parity_fixture.py
"""

import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "src"))

from poopcam.detector import Detection, Detector, TiledDetector, letterbox  # noqa: E402

NAMES = ["Home", "Poop"]


class FakeSession:
    class _In:
        name = "images"

    def get_inputs(self):
        return [self._In()]


def make_cases() -> list[dict]:
    rng = np.random.default_rng(7)
    cases = []
    for frame_w, frame_h in [(1280, 720), (720, 1280), (640, 640), (1920, 1080)]:
        anchors = 300
        out = np.zeros((1, 4 + len(NAMES), anchors), dtype=np.float32)
        out[0, :4] = rng.uniform(40, 600, (4, anchors)).astype(np.float32)
        out[0, 2:4] = rng.uniform(20, 200, (2, anchors)).astype(np.float32)
        # 低いスコアを多数、高いスコアを少数 (重なるボックスで NMS も働かせる)
        out[0, 4:] = rng.uniform(0, 0.45, (len(NAMES), anchors)).astype(np.float32)
        hot = rng.choice(anchors, 40, replace=False)
        out[0, 4 + rng.integers(0, len(NAMES), 40), hot] = rng.uniform(0.5, 0.99, 40)
        out[0, 0, hot[:10]] = out[0, 0, hot[0]] + rng.uniform(-8, 8, 10)  # 近くに寄せる
        out[0, 1, hot[:10]] = out[0, 1, hot[0]] + rng.uniform(-8, 8, 10)

        det = Detector(FakeSession(), class_names=NAMES, target_classes=None)
        _, info = letterbox(np.zeros((frame_h, frame_w, 3), np.uint8), 640)
        for targets in (None, ["Poop"]):
            det.target_classes = set(targets) if targets else None
            res = det.postprocess(out, info, (frame_h, frame_w, 3))
            cases.append({
                "frame": [frame_w, frame_h],
                "anchors": anchors,
                "targets": targets,
                "data": [round(float(v), 6) for v in out.reshape(-1)],
                "letterbox": {"scale": info.scale, "left": info.pad_x, "top": info.pad_y},
                "expected": [
                    {"label": d.label, "confidence": d.confidence, "box": list(d.box)} for d in res
                ],
            })
    return cases


class TileRecorder:
    """TiledDetector に渡す偽の検出器。渡されたタイルの位置を記録し、置いた物を見つけたことにする。

    画像 (frame) の各画素には、元の画像での位置 (x, y) を入れておく。タイルの左上の画素から、
    そのタイルの位置が分かる。
    """

    target_classes = None
    class_names = NAMES
    iou_threshold = 0.45

    def __init__(self, objects: list[tuple[str, tuple[int, int, int, int]]],
                 rng: np.random.Generator) -> None:
        self.objects = objects
        self.rng = rng
        self.windows: list[list[int]] = []
        self.per_tile: list[list[Detection]] = []

    def detect(self, tile: np.ndarray) -> list[Detection]:
        ox, oy = int(tile[0, 0, 0]), int(tile[0, 0, 1])
        tw, th = tile.shape[1], tile.shape[0]
        self.windows.append([ox, oy, ox + tw, oy + th])
        found = []
        for label, (ax1, ay1, ax2, ay2) in self.objects:
            ix1, iy1 = max(ax1, ox), max(ay1, oy)
            ix2, iy2 = min(ax2, ox + tw), min(ay2, oy + th)
            if ix2 - ix1 < 1 or iy2 - iy1 < 1:
                continue
            conf = float(np.float32(self.rng.uniform(0.5, 0.99)))
            found.append(Detection(label, conf, (ix1 - ox, iy1 - oy, ix2 - ox, iy2 - oy)))
        self.per_tile.append(found)
        return found


def make_tile_cases() -> list[dict]:
    """タイルの分け方と、タイルごとの結果のまとめ方 (TiledDetector) を JS と比べるための固定データ。

    画像の上に物を置き、その物が入るタイルごとに (タイルの中の座標で) 見つけたことにする。
    重なったタイルでは同じ物を何度も見つけるので、まとめ方 (NMS) も働く。
    """
    rng = np.random.default_rng(11)
    cases = []
    # (幅, 高さ, 列, 行, 重なり, 範囲全体も見るか)。10x6 の 3 列・重なり 0.5 は、ちょうど .5 の丸め
    # (2.5) が起きる。範囲全体も見るときは、境目で切れる大きな物も置く
    # (含まれる枠を消す処理も比べる)
    for w, h, cols, rows, overlap, full in [(3840, 2160, 4, 2, 0.2, False),
                                            (3840, 2160, 3, 2, 0.2, False),
                                            (2868, 1320, 4, 2, 0.2, False),
                                            (1280, 720, 4, 3, 0.25, False),
                                            (1001, 999, 6, 5, 0.5, False),
                                            (10, 6, 3, 2, 0.5, False),
                                            (5, 3, 4, 2, 0.2, False),
                                            (3840, 2160, 4, 2, 0.2, True),
                                            (1280, 720, 4, 2, 0.2, True),
                                            (2868, 1320, 2, 2, 0.2, True)]:
        objects = []
        for i in range(8):
            # 範囲全体も見るときは、半分の物を大きくする (幅の 1/6〜1/2。タイルの境目をまたぐ)
            lo, hi = (w // 6, w // 2) if full and i % 2 else (w // 40, w // 12)
            ow, oh = (int(v) for v in rng.integers(max(2, lo), max(3, hi), 2))
            oh = min(oh, h - 1)
            x1, y1 = int(rng.integers(0, max(1, w - ow))), int(rng.integers(0, max(1, h - oh)))
            objects.append((NAMES[int(rng.integers(0, len(NAMES)))],
                            (x1, y1, min(w, x1 + ow), min(h, y1 + oh))))

        fake = TileRecorder(objects, rng)
        frame = np.zeros((h, w, 2), dtype=np.int32)
        frame[..., 0] = np.arange(w)[None, :]
        frame[..., 1] = np.arange(h)[:, None]
        res = TiledDetector(fake, cols=cols, rows=rows, overlap=overlap, full=full).detect(frame)
        cases.append({
            "frame": [w, h], "cols": cols, "rows": rows, "overlap": overlap, "full": full,
            "windows": fake.windows,
            "per_tile": [[{"label": d.label, "confidence": d.confidence, "box": list(d.box)}
                          for d in ds] for ds in fake.per_tile],
            "expected": [{"label": d.label, "confidence": d.confidence, "box": list(d.box)}
                         for d in res],
        })
    return cases


if __name__ == "__main__":
    dest = HERE / "fixtures" / "parity.json"
    cases = make_cases()
    # JSON にした値 (小数 6 桁) で Python 側も計算し直す: JS が読む値と同じ入力にするため
    for c in cases:
        out = np.array(c["data"], dtype=np.float32).reshape(1, 2 + 4, c["anchors"])
        det = Detector(FakeSession(), class_names=NAMES,
                       target_classes=c["targets"])
        lb = c["letterbox"]
        from poopcam.detector import LetterboxInfo
        res = det.postprocess(out, LetterboxInfo(lb["scale"], lb["left"], lb["top"]),
                              (c["frame"][1], c["frame"][0], 3))
        c["expected"] = [
            {"label": d.label, "confidence": d.confidence, "box": list(d.box)} for d in res
        ]
    tiles = make_tile_cases()
    dest.write_text(json.dumps({"names": NAMES, "cases": cases, "tiles": tiles}), encoding="utf-8")
    print(f"{dest} ({dest.stat().st_size // 1024} KB) / 検出数:",
          [len(c["expected"]) for c in cases],
          "/ タイル (まとめる前 → あと):",
          [f"{sum(map(len, t['per_tile']))}→{len(t['expected'])}" for t in tiles])
