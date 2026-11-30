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


def original_name(image_name: str) -> str:
    """Roboflow の拡張コピー (xxx.rf.<hash>.jpg) から元の写真の名前を取り出す。"""
    return image_name.split(".rf.")[0]


def label_dir_for(image_dir: Path) -> Path:
    """画像フォルダに対応するラベルフォルダ (ultralytics と同じく最後の images を labels に替える)。

    train/images → train/labels、images/train → labels/train のどちらの形式にも対応する。
    """
    parts = list(image_dir.parts)
    if "images" not in parts:
        raise ValueError(f"画像フォルダのパスに images が含まれていません: {image_dir}")
    i = len(parts) - 1 - parts[::-1].index("images")
    parts[i] = "labels"
    return Path(*parts)


def group_split(image_dir: Path, out_dir: Path, val_fraction: float = 0.15,
                seed: int = 0) -> tuple[Path, Path]:
    """学習用の画像フォルダを、元写真ごとにまとめて train / val に分けてコピーする。

    拡張コピーを画像単位でランダムに分けると、同じ元写真が学習と検証の両方に入り、
    検証の精度が実際より高く出てしまう。元写真単位で分けてこれを防ぐ。
    out_dir の train / val は毎回作り直す (前回の分割が残ると、画像を足して分け直したときに
    同じ写真が両方に入るため)。
    """
    import random
    import shutil

    label_dir = label_dir_for(image_dir)
    images = sorted(p for p in image_dir.iterdir() if p.is_file())
    groups: dict[str, list[Path]] = {}
    for img in images:
        groups.setdefault(original_name(img.name), []).append(img)

    names = sorted(groups)
    random.Random(seed).shuffle(names)
    target = int(len(images) * val_fraction)
    val_names: set[str] = set()
    count = 0
    for name in names:
        if count >= target:
            break
        val_names.add(name)
        count += len(groups[name])

    for split in ("train", "val"):
        shutil.rmtree(out_dir / split, ignore_errors=True)
        (out_dir / split / "images").mkdir(parents=True)
        (out_dir / split / "labels").mkdir(parents=True)
    for name, imgs in groups.items():
        split = "val" if name in val_names else "train"
        for img in imgs:
            label = label_dir / (img.stem + ".txt")
            shutil.copy2(img, out_dir / split / "images" / img.name)
            if label.exists():
                shutil.copy2(label, out_dir / split / "labels" / label.name)
    print(f"元写真 {len(groups)} 枚を分割: train {len(images) - count} / val {count} 画像")
    return out_dir / "train", out_dir / "val"


def resolve_split_entry(value: str, base: Path, root: Path) -> Path | None:
    """data.yaml の 1 つの指定 (画像フォルダか、画像の一覧を書いた .txt) を実在するパスにする。

    見つからなければ None。
    """
    for cand in (base / value, root / value, root / Path(value).name,
                 root / value.replace("../", "")):
        cand = cand.resolve()
        if cand.is_dir() or cand.is_file():
            return cand
    return None


def prepare_data_yaml(data_yaml: Path, out_dir: Path) -> Path:
    """data.yaml の画像の指定を、data.yaml 基準の絶対パスに直したコピーを作る。

    Roboflow の data.yaml は `train: ../train/images` のように 1 つ上を指していることが多く、
    置き場所によっては見つからない。実在するフォルダを探して絶対パスで書き直す。
    ultralytics と同じく、画像フォルダのほか、画像の一覧ファイル (train.txt など) と
    それらのリストも指定できる。見つかった指定は、別のフォルダで置き換えない。
    """
    data_yaml = data_yaml.resolve()
    root = data_yaml.parent
    cfg = yaml.safe_load(data_yaml.read_text(encoding="utf-8"))
    base = Path(cfg["path"]) if cfg.get("path") else root
    if not base.is_absolute():
        base = (root / base).resolve()

    for key, candidates in SPLIT_DIRS.items():
        value = cfg.get(key)
        if isinstance(value, list):
            # 複数の指定は書いたとおりに使う (1 つでも見つからなければ止める)
            resolved: list[str] = []
            for item in value:
                entry = resolve_split_entry(str(item), base, root)
                if entry is None:
                    raise FileNotFoundError(f"{key} の {item} が見つかりません ({data_yaml})")
                resolved.append(str(entry))
            cfg[key] = resolved
            continue
        found = resolve_split_entry(value, base, root) if isinstance(value, str) else None
        if found is None:
            # 指定がないか見つからない: Roboflow などでよくある置き場所のフォルダを探す
            found = next(((root / c).resolve() for c in candidates if (root / c).is_dir()), None)
        if found is not None:
            cfg[key] = str(found)
        elif key == "train":
            raise FileNotFoundError(f"train の画像フォルダが見つかりません ({data_yaml})")
        else:
            cfg.pop(key, None)
    cfg.pop("path", None)

    out_dir.mkdir(parents=True, exist_ok=True)
    # 検証用データが無ければ、train から元写真単位で切り出す
    if "val" not in cfg:
        if isinstance(cfg["train"], list) or not Path(cfg["train"]).is_dir():
            raise ValueError(
                "検証用データ (val) がありません。train が画像の一覧ファイルやリストのときは、"
                f"val も指定してください ({data_yaml})"
            )
        train_split, val_split = group_split(Path(cfg["train"]), out_dir / "split")
        cfg["train"] = str(train_split / "images")
        cfg["val"] = str(val_split / "images")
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
    metrics = model.val(data=str(data), project=str(HERE / "runs"),
                        name=f"{args.name}-val", exist_ok=True)
    print(f"mAP50: {metrics.box.map50:.3f}  mAP50-95: {metrics.box.map:.3f}")


if __name__ == "__main__":
    main()
