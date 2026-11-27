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
