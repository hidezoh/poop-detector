"""web-camera/detector.js の後処理が Python 版 (src/poop_detector/detector.py) と同じ結果になるかを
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

from poop_detector.detector import Detector, letterbox  # noqa: E402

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


if __name__ == "__main__":
    dest = HERE / "fixtures" / "parity.json"
    cases = make_cases()
    # JSON にした値 (小数 6 桁) で Python 側も計算し直す: JS が読む値と同じ入力にするため
    for c in cases:
        out = np.array(c["data"], dtype=np.float32).reshape(1, 2 + 4, c["anchors"])
        det = Detector(FakeSession(), class_names=NAMES,
                       target_classes=c["targets"])
        lb = c["letterbox"]
        from poop_detector.detector import LetterboxInfo
        res = det.postprocess(out, LetterboxInfo(lb["scale"], lb["left"], lb["top"]),
                              (c["frame"][1], c["frame"][0], 3))
        c["expected"] = [
            {"label": d.label, "confidence": d.confidence, "box": list(d.box)} for d in res
        ]
    dest.write_text(json.dumps({"names": NAMES, "cases": cases}), encoding="utf-8")
    print(f"{dest} ({dest.stat().st_size // 1024} KB) / 検出数:",
          [len(c["expected"]) for c in cases])
