"""YOLOv8 の重み (.pt) を ONNX にエクスポートして src/poop_detector/models/ に置く。

初期セットアップ (COCO 学習済みの yolov8n を使い "dog" で代用する場合):
    python training/export_onnx.py              # yolov8n.pt を自動ダウンロードして変換

カスタムモデル:
    python training/export_onnx.py --weights training/runs/poop/weights/best.pt --output poop.onnx

クラス名は ONNX のメタデータ (names) に埋め込まれ、detector.py が自動で読む。
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODELS_DIR = ROOT / "src" / "poop_detector" / "models"


def main() -> None:
    p = argparse.ArgumentParser(description="YOLOv8 → ONNX エクスポート")
    p.add_argument("--weights", default="yolov8n.pt")
    p.add_argument("--imgsz", type=int, default=640, help=".env の INPUT_SIZE と合わせる")
    p.add_argument("--opset", type=int, default=12)
    p.add_argument("--output", default=None, help="models/ 内のファイル名 (省略時は重みと同名)")
    args = p.parse_args()

    from ultralytics import YOLO

    model = YOLO(args.weights)
    exported = Path(model.export(format="onnx", imgsz=args.imgsz, opset=args.opset,
                                 simplify=True, dynamic=False))
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    dest = MODELS_DIR / (args.output or exported.name)
    shutil.copy2(exported, dest)
    print(f"ONNX を配置しました: {dest}")
    print(f"クラス: {model.names}")


if __name__ == "__main__":
    main()
