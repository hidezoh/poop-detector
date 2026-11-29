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


def test_group_split_keeps_augmented_copies_together(tmp_path):
    from train import group_split

    train = tmp_path / "train"
    (train / "images").mkdir(parents=True)
    (train / "labels").mkdir(parents=True)
    # 元写真 20 枚、それぞれに拡張コピーが 3 枚ずつ
    for i in range(20):
        for k in range(3):
            stem = f"IMG_{i:03d}_jpg.rf.{k:02d}abc"
            (train / "images" / f"{stem}.jpg").write_bytes(b"x")
            (train / "labels" / f"{stem}.txt").write_text("1 0.5 0.5 0.1 0.1\n")

    tr, va = group_split(train, tmp_path / "out", val_fraction=0.2, seed=1)

    def originals(d):
        return {original_name(p.name) for p in (d / "images").iterdir()}

    def original_name(n):
        return n.split(".rf.")[0]

    assert originals(tr).isdisjoint(originals(va))  # 同じ元写真が両方に入らない
    assert len(list((va / "images").iterdir())) == len(list((va / "labels").iterdir()))
    assert 0 < len(list((va / "images").iterdir())) < 60
