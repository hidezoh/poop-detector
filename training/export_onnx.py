"""YOLOv8 / YOLO-World の重み (.pt) を ONNX にエクスポートして src/poop_detector/models/ に置く。

初期セットアップ (COCO 学習済みの yolov8n を使い "dog" で代用する場合):
    python training/export_onnx.py              # yolov8n.pt を自動ダウンロードして変換

カスタムモデル:
    python training/export_onnx.py --weights training/runs/poop/weights/best.pt --output poop.onnx

YOLO-World (学習なしで、文字で指定したクラスを検出する):
    pip install -e ".[world]"
    python training/export_onnx.py --weights yolov8s-worldv2.pt \
        --classes "dog poop" "dog feces" --output poop-world.onnx
    # .env: MODEL_PATH=src/poop_detector/models/poop-world.onnx
    #       TARGET_CLASSES=["dog poop","dog feces"]
  クラスは ONNX に焼き込まれるので、ラズパイ側に CLIP は不要。出力形式は YOLOv8 と同じ。

クラス名は ONNX のメタデータ (names) に埋め込まれ、detector.py が自動で読む。
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODELS_DIR = ROOT / "src" / "poop_detector" / "models"


def encode_classes_open_clip(classes: list[str], clip_weights: str | None = None):
    """YOLO-World 用のテキスト埋め込みを open_clip で作る。

    ultralytics の set_classes() は GitHub 版の `clip` パッケージ (OpenAI CLIP ViT-B/32)
    を要求するが、同じ OpenAI の重みを PyPI の open_clip_torch で読み、
    L2 正規化した埋め込みを渡せば同じ結果になる。
    clip_weights を省略すると Hugging Face (timm/vit_base_patch32_clip_224.openai) から取得する。
    """
    import open_clip
    import torch

    # OpenAI の CLIP は QuickGELU で学習されている。ローカルファイルを渡すと open_clip が
    # 自動で切り替えないため、quickgelu 版の構成を明示する (違うと埋め込みがずれて精度が落ちる)
    model, _, _ = open_clip.create_model_and_transforms(
        "ViT-B-32-quickgelu", pretrained=clip_weights or "openai",
    )
    tokenizer = open_clip.get_tokenizer("ViT-B-32-quickgelu")
    model.eval()
    with torch.no_grad():
        feats = model.encode_text(tokenizer(classes)).float()
    feats = feats / feats.norm(p=2, dim=-1, keepdim=True)
    return feats.reshape(1, len(classes), -1)


def set_world_classes(model, classes: list[str], clip_weights: str | None = None) -> None:
    """YOLOWorld.set_classes() と同じことを open_clip の埋め込みで行う。"""
    inner = model.model
    inner.txt_feats = encode_classes_open_clip(classes, clip_weights)
    inner.model[-1].nc = len(classes)
    inner.names = dict(enumerate(classes))


def main() -> None:
    p = argparse.ArgumentParser(description="YOLOv8 / YOLO-World → ONNX エクスポート")
    p.add_argument("--weights", default="yolov8n.pt")
    p.add_argument("--imgsz", type=int, default=640, help=".env の INPUT_SIZE と合わせる")
    p.add_argument("--opset", type=int, default=12)
    p.add_argument("--output", default=None, help="models/ 内のファイル名 (省略時は重みと同名)")
    p.add_argument("--classes", nargs="+", default=None,
                   help="YOLO-World のみ: 検出したいものを英語で (例: 'dog poop')")
    p.add_argument("--clip-weights", default=None,
                   help="YOLO-World のみ: ダウンロード済みの CLIP ViT-B/32 (open_clip 形式) のパス")
    args = p.parse_args()

    from ultralytics import YOLO

    model = YOLO(args.weights)
    if args.classes:
        if "world" not in Path(args.weights).name.lower():
            p.error("--classes は YOLO-World の重み (yolov8s-worldv2.pt など) でのみ使えます")
        set_world_classes(model, args.classes, args.clip_weights)
    exported = Path(model.export(format="onnx", imgsz=args.imgsz, opset=args.opset,
                                 simplify=True, dynamic=False))
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    dest = MODELS_DIR / (args.output or exported.name)
    shutil.copy2(exported, dest)
    print(f"ONNX を配置しました: {dest}")
    print(f"クラス: {model.names}")


if __name__ == "__main__":
    main()
