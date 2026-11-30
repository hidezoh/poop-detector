"""training/train.py の data.yaml 補正のテスト (ultralytics は使わない)。"""

import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "training"))
from train import prepare_data_yaml  # noqa: E402


def make_roboflow_layout(root: Path, splits=("train", "valid", "test")) -> Path:
    for s in splits:
        (root / s / "images").mkdir(parents=True)
        (root / s / "labels").mkdir(parents=True)
    data = root / "data.yaml"
    data.write_text(yaml.safe_dump({
        "train": "../train/images", "val": "../valid/images", "test": "../test/images",
        "nc": 1, "names": ["poop"],
    }))
    return data


def test_fixes_roboflow_relative_paths(tmp_path):
    data = make_roboflow_layout(tmp_path / "dog-poop")
    fixed = yaml.safe_load(prepare_data_yaml(data, tmp_path / "out").read_text())
    assert fixed["train"] == str((tmp_path / "dog-poop/train/images").resolve())
    assert fixed["val"] == str((tmp_path / "dog-poop/valid/images").resolve())
    assert fixed["test"] == str((tmp_path / "dog-poop/test/images").resolve())
    assert fixed["names"] == ["poop"]


def test_drops_missing_test_split(tmp_path):
    data = make_roboflow_layout(tmp_path / "ds", splits=("train", "valid"))
    fixed = yaml.safe_load(prepare_data_yaml(data, tmp_path / "out").read_text())
    assert "test" not in fixed


def test_keeps_standard_layout_with_path(tmp_path):
    root = tmp_path / "ds"
    (root / "images/train").mkdir(parents=True)
    (root / "images/val").mkdir(parents=True)
    data = root / "data.yaml"
    data.write_text(yaml.safe_dump({"path": ".", "train": "images/train", "val": "images/val",
                                    "names": {0: "poop"}}))
    fixed = yaml.safe_load(prepare_data_yaml(data, tmp_path / "out").read_text())
    assert fixed["train"] == str((root / "images/train").resolve())
    assert "path" not in fixed


def test_missing_train_raises(tmp_path):
    (tmp_path / "ds").mkdir()
    data = tmp_path / "ds/data.yaml"
    data.write_text(yaml.safe_dump({"train": "nope", "val": "nope2", "names": ["poop"]}))
    with pytest.raises(FileNotFoundError, match="train"):
        prepare_data_yaml(data, tmp_path / "out")


def test_original_name_strips_roboflow_suffix():
    from train import original_name

    assert original_name("IMG_0833_jpg.rf.f231bee3be0cc43f.jpg") == "IMG_0833_jpg"
    assert original_name("plain.jpg") == "plain.jpg"


def make_images(image_dir: Path, label_dir: Path, originals: range, copies: int = 3) -> None:
    """元写真ごとに Roboflow の拡張コピー (xxx.rf.<hash>.jpg) とラベルを作る。"""
    image_dir.mkdir(parents=True, exist_ok=True)
    label_dir.mkdir(parents=True, exist_ok=True)
    for i in originals:
        for k in range(copies):
            stem = f"IMG_{i:03d}_jpg.rf.{k:02d}abc"
            (image_dir / f"{stem}.jpg").write_bytes(b"x")
            (label_dir / f"{stem}.txt").write_text("1 0.5 0.5 0.1 0.1\n")


def originals_in(split_dir: Path) -> set[str]:
    from train import original_name

    return {original_name(p.name) for p in (split_dir / "images").iterdir()}


def test_group_split_keeps_augmented_copies_together(tmp_path):
    from train import group_split

    train = tmp_path / "train"
    make_images(train / "images", train / "labels", range(20))  # 元写真 20 枚 × 拡張 3 枚

    tr, va = group_split(train / "images", tmp_path / "out", val_fraction=0.2, seed=1)

    assert originals_in(tr).isdisjoint(originals_in(va))  # 同じ元写真が両方に入らない
    assert len(list((va / "images").iterdir())) == len(list((va / "labels").iterdir()))
    assert 0 < len(list((va / "images").iterdir())) < 60


def test_group_split_rebuilds_previous_split(tmp_path):
    """画像を足して分け直しても、前回の分割の画像が残って train と val の両方に入らない。"""
    from train import group_split

    train = tmp_path / "train"
    out = tmp_path / "out"
    make_images(train / "images", train / "labels", range(20))
    group_split(train / "images", out)
    make_images(train / "images", train / "labels", range(20, 30))  # 10 枚足す

    tr, va = group_split(train / "images", out)

    assert originals_in(tr).isdisjoint(originals_in(va))
    assert len(originals_in(tr) | originals_in(va)) == 30
    total = len(list((tr / "images").iterdir())) + len(list((va / "images").iterdir()))
    assert total == 90


def test_label_dir_for_both_layouts(tmp_path):
    from train import label_dir_for

    assert label_dir_for(tmp_path / "ds/train/images") == tmp_path / "ds/train/labels"
    assert label_dir_for(tmp_path / "ds/images/train") == tmp_path / "ds/labels/train"
    with pytest.raises(ValueError):
        label_dir_for(tmp_path / "ds/train")


def test_makes_val_split_for_images_train_layout(tmp_path):
    """images/train + labels/train 形式で検証用データがないときも、元写真単位で分けて作る。"""
    root = tmp_path / "ds"
    make_images(root / "images/train", root / "labels/train", range(20))
    data = root / "data.yaml"
    data.write_text(yaml.safe_dump({"train": "images/train", "names": ["poop"]}))

    fixed = yaml.safe_load(prepare_data_yaml(data, tmp_path / "out").read_text())

    train_dir, val_dir = Path(fixed["train"]).parent, Path(fixed["val"]).parent
    assert originals_in(train_dir).isdisjoint(originals_in(val_dir))
    val_images = list((val_dir / "images").iterdir())
    assert len(list((val_dir / "labels").iterdir())) == len(val_images) > 0


def test_keeps_image_list_files(tmp_path):
    """train.txt / val.txt (画像の一覧ファイル) は、標準のフォルダがあっても置き換えない。"""
    root = tmp_path / "ds"
    (root / "images/train").mkdir(parents=True)  # 一覧とは別に、標準の置き場所もある
    (root / "train.txt").write_text("./images/train/a.jpg\n")
    (root / "val.txt").write_text("./images/train/b.jpg\n")
    data = root / "data.yaml"
    data.write_text(yaml.safe_dump({"train": "train.txt", "val": "val.txt", "names": ["poop"]}))
    fixed = yaml.safe_load(prepare_data_yaml(data, tmp_path / "out").read_text())
    assert fixed["train"] == str((root / "train.txt").resolve())
    assert fixed["val"] == str((root / "val.txt").resolve())


def test_keeps_list_of_dirs(tmp_path):
    root = tmp_path / "ds"
    for d in ("images/train1", "images/train2", "images/val"):
        (root / d).mkdir(parents=True)
    data = root / "data.yaml"
    data.write_text(yaml.safe_dump({"path": ".", "train": ["images/train1", "images/train2"],
                                    "val": "images/val", "names": ["poop"]}))
    fixed = yaml.safe_load(prepare_data_yaml(data, tmp_path / "out").read_text())
    assert fixed["train"] == [str((root / "images/train1").resolve()),
                              str((root / "images/train2").resolve())]


def test_list_with_missing_entry_raises(tmp_path):
    root = tmp_path / "ds"
    (root / "images/train1").mkdir(parents=True)
    (root / "images/train").mkdir(parents=True)
    data = root / "data.yaml"
    data.write_text(yaml.safe_dump({"train": ["images/train1", "images/nope"],
                                    "names": ["poop"]}))
    with pytest.raises(FileNotFoundError, match="images/nope"):
        prepare_data_yaml(data, tmp_path / "out")


def test_image_list_without_val_asks_for_val(tmp_path):
    """train が一覧ファイルで val がないときは、フォルダ単位で分けられないので指定を求める。"""
    root = tmp_path / "ds"
    root.mkdir()
    (root / "train.txt").write_text("./a.jpg\n")
    data = root / "data.yaml"
    data.write_text(yaml.safe_dump({"train": "train.txt", "names": ["poop"]}))
    with pytest.raises(ValueError, match="val も指定"):
        prepare_data_yaml(data, tmp_path / "out")
