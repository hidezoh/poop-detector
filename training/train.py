"""YOLOv8 のファインチューニング (フン検出モデルの学習)。

ラズパイではなく、GPU のある PC か Google Colab で実行する。
    pip install -e ".[training]"
    python training/train.py --data training/dataset/data.yaml --epochs 100

学習結果は training/runs/<name>/weights/best.pt に出力される。
続けて training/export_onnx.py で ONNX に変換し、ラズパイへコピーする。
"""

from __future__ import annotations

import argparse
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> None:
    p = argparse.ArgumentParser(description="YOLOv8 ファインチューニング")
    p.add_argument("--data", default=str(HERE / "dataset" / "data.yaml"),
                   help="YOLO 形式のデータセット定義 (data.yaml)")
    p.add_argument("--model", default="yolov8n.pt", help="ベースの学習済みモデル")
    p.add_argument("--epochs", type=int, default=100)
    p.add_argument("--imgsz", type=int, default=640,
                   help="学習画像サイズ。ラズパイで 320 推論するなら 320 で学習してもよい")
    p.add_argument("--batch", type=int, default=16)
    p.add_argument("--device", default=None, help="0 (GPU), cpu, mps など。省略で自動")
    p.add_argument("--name", default="poop")
    args = p.parse_args()

    from ultralytics import YOLO

    model = YOLO(args.model)
    model.train(
        data=args.data,
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=args.device,
        project=str(HERE / "runs"),
        name=args.name,
        patience=20,
        # 芝生・土・照明の変化に強くするための拡張 (屋外カメラ想定)
        hsv_h=0.015, hsv_s=0.6, hsv_v=0.5,
        degrees=10.0, flipud=0.5, fliplr=0.5,
    )
    metrics = model.val()
    print(f"mAP50: {metrics.box.map50:.3f}  mAP50-95: {metrics.box.map:.3f}")


if __name__ == "__main__":
    main()
