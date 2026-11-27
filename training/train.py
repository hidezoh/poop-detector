"""YOLOv8 のファインチューニング (フン検出モデルの学習)。

ラズパイではなく、GPU のある PC / Apple Silicon の Mac / Google Colab で実行する。
    pip install -e ".[training]"
    python training/train.py --data training/dataset/data.yaml --epochs 100

Roboflow Universe から「YOLOv8」形式で書き出した zip を展開したフォルダもそのまま使える
(data.yaml の ../train/images のような相対パスは自動で直す)。
    python training/train.py --data training/dataset/dog-poop/data.yaml

学習結果は training/runs/<name>/weights/best.pt に出力される。
続けて training/export_onnx.py で ONNX に変換し、ラズパイへコピーする。
"""

from __future__ import annotations

import argparse
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent

# Roboflow の書き出しでよくあるフォルダ名 (data.yaml のキー → 候補)
SPLIT_DIRS = {
    "train": ["train/images", "images/train"],
    "val": ["valid/images", "val/images", "images/val", "images/valid"],
    "test": ["test/images", "images/test"],
}


def prepare_data_yaml(data_yaml: Path, out_dir: Path) -> Path:
    """data.yaml の画像フォルダを data.yaml 基準の絶対パスに直したコピーを作る。

    Roboflow の data.yaml は `train: ../train/images` のように 1 つ上を指していることが多く、
    置き場所によっては見つからない。実在するフォルダを探して絶対パスで書き直す。
    """
    data_yaml = data_yaml.resolve()
    root = data_yaml.parent
    cfg = yaml.safe_load(data_yaml.read_text(encoding="utf-8"))
    base = Path(cfg["path"]) if cfg.get("path") else root
    if not base.is_absolute():
        base = (root / base).resolve()

    for key, candidates in SPLIT_DIRS.items():
        value = cfg.get(key)
        found: Path | None = None
        if isinstance(value, str):
            for cand in (base / value, root / value, root / Path(value).name,
                         root / value.replace("../", "")):
                if cand.resolve().is_dir():
                    found = cand.resolve()
                    break
        if found is None:
            found = next(((root / c).resolve() for c in candidates if (root / c).is_dir()), None)
        if found is not None:
            cfg[key] = str(found)
        elif key in ("train", "val"):
            raise FileNotFoundError(f"{key} の画像フォルダが見つかりません ({data_yaml})")
        else:
            cfg.pop(key, None)
    cfg.pop("path", None)

    out_dir.mkdir(parents=True, exist_ok=True)
    fixed = out_dir / "data.resolved.yaml"
    fixed.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return fixed


def default_device() -> str | None:
    try:
        import torch

        if torch.cuda.is_available():
            return "0"
        if torch.backends.mps.is_available():
            return "mps"  # Apple Silicon の GPU
    except ImportError:
        pass
    return None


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

    data = prepare_data_yaml(Path(args.data), HERE / "runs" / args.name)
    cfg = yaml.safe_load(data.read_text(encoding="utf-8"))
    print(f"データセット: {data}\n  クラス: {cfg.get('names')}")

    model = YOLO(args.model)
    model.train(
        data=str(data),
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=args.device or default_device(),
        project=str(HERE / "runs"),
        name=args.name,
        exist_ok=True,
        patience=20,
        # 芝生・土・照明の変化に強くするための拡張 (屋外カメラ想定)
        hsv_h=0.015, hsv_s=0.6, hsv_v=0.5,
        degrees=10.0, flipud=0.5, fliplr=0.5,
    )
    metrics = model.val(data=str(data))
    print(f"mAP50: {metrics.box.map50:.3f}  mAP50-95: {metrics.box.map:.3f}")


if __name__ == "__main__":
    main()
