"""training/strip_onnx_metadata.py のテスト。

小さな ONNX を作って確かめる (ultralytics は使わない)。
"""

import sys
from pathlib import Path

import pytest

onnx = pytest.importorskip("onnx")
ort = pytest.importorskip("onnxruntime")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "training"))
from strip_onnx_metadata import leftovers, main, scrub  # noqa: E402

from poopcam.detector import _read_class_names  # noqa: E402

DESCRIPTION = "Ultralytics best model trained on /Users/alice/dev/poop/training/runs/poop/data.yaml"


def make_model(props: dict[str, str], node_name: str = "identity") -> "onnx.ModelProto":
    from onnx import TensorProto, helper

    graph = helper.make_graph(
        [helper.make_node("Identity", ["x"], ["y"], name=node_name)], "g",
        [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1])],
        [helper.make_tensor_value_info("y", TensorProto.FLOAT, [1])],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 12)])
    model.ir_version = 8
    for key, value in props.items():
        entry = model.metadata_props.add()
        entry.key, entry.value = key, value
    return model


def save(tmp_path: Path, props: dict[str, str], name: str = "model.onnx", **kw) -> Path:
    path = tmp_path / name
    onnx.save(make_model(props, **kw), str(path))
    return path


def props_of(path: Path) -> dict[str, str]:
    return {p.key: p.value for p in onnx.load(str(path)).metadata_props}


@pytest.mark.parametrize("text,expected", [
    ("trained on /Users/alice/dev/poop/data.resolved.yaml", "trained on data.resolved.yaml"),
    ("/home/bob/work/model.pt and /tmp/x/y.yaml", "model.pt and y.yaml"),
    (r"C:\Users\carol\runs\data.yaml", "data.yaml"),
    ("{'data': '/Volumes/disk/set/data.yaml', 'batch': 1}", "{'data': 'data.yaml', 'batch': 1}"),
    ("{0: 'Home', 1: 'Poop'}", "{0: 'Home', 1: 'Poop'}"),
])
def test_scrub(text, expected):
    assert scrub(text) == expected


@pytest.mark.parametrize("text", [
    "AGPL-3.0 License (https://ultralytics.com/license)",       # s:/ をドライブ文字と見ない
    "https://docs.ultralytics.com",
    "https://example.com/home/guide and http://localhost:8000/tmp/x",   # URL の途中の /home/ など
    "ftp://host/Users/page",
])
def test_scrub_leaves_urls_alone(text):
    assert scrub(text) == text


def test_scrub_does_not_touch_a_path_it_cannot_recognize_but_main_would_refuse():
    # file:///Users/... は、パスの始まりとは見ない (URL の一部のため)。
    # 残った文字列は leftovers が検出して、main は書き出さない
    text = "file:///Users/alice/x.yaml"
    assert scrub(text) == text
    assert leftovers(text.encode()) == ["/Users/"]


def test_scrub_never_keeps_the_user_name_even_if_the_path_has_spaces():
    out = scrub("/Users/alice/dev/Dog Poop.v2i/data.yaml")
    assert "alice" not in out and "/Users" not in out


def test_strip_writes_a_clean_copy_and_keeps_class_names(tmp_path, capsys):
    src = save(tmp_path, {"description": DESCRIPTION, "names": "{0: 'Home', 1: 'Poop'}",
                          "imgsz": "[640, 640]"})
    out = tmp_path / "clean.onnx"
    assert main([str(src), "-o", str(out)]) == 0
    assert "description" in capsys.readouterr().out

    data = out.read_bytes()
    assert b"/Users/" not in data and b"alice" not in data
    props = props_of(out)
    assert props["description"] == "Ultralytics best model trained on data.yaml"
    assert props["names"] == "{0: 'Home', 1: 'Poop'}" and props["imgsz"] == "[640, 640]"
    assert b"/Users/alice" in src.read_bytes()          # 元のファイルは変えない


def test_cleaned_model_still_loads_and_class_names_are_readable(tmp_path):
    src = save(tmp_path, {"description": DESCRIPTION, "names": "{0: 'Home', 1: 'Poop'}"})
    out = tmp_path / "clean.onnx"
    assert main([str(src), "-o", str(out)]) == 0
    session = ort.InferenceSession(str(out), providers=["CPUExecutionProvider"])
    assert _read_class_names(session) == ["Home", "Poop"]   # detector.py が読むのと同じ方法


def test_in_place(tmp_path):
    path = save(tmp_path, {"description": DESCRIPTION})
    assert main([str(path), "--in-place"]) == 0
    assert b"/Users/" not in path.read_bytes()
    assert not list(tmp_path.glob("*.tmp"))             # 一時ファイルが残らない


def test_no_change_when_there_is_no_path(tmp_path, capsys):
    src = save(tmp_path, {"names": "{0: 'Poop'}"})
    out = tmp_path / "out.onnx"
    assert main([str(src), "-o", str(out)]) == 0
    assert "変更なし" in capsys.readouterr().out


def test_refuses_to_write_when_a_path_remains_outside_the_metadata(tmp_path, capsys):
    # ノード名のように、メタデータ以外の場所に残ったパスは、書き換えずに止める
    src = save(tmp_path, {"description": DESCRIPTION}, node_name="/Users/alice/secret/node")
    out = tmp_path / "out.onnx"
    assert main([str(src), "-o", str(out)]) == 1
    assert not out.exists()
    assert "/Users/" in capsys.readouterr().err


def test_either_output_or_in_place_is_required(tmp_path):
    src = save(tmp_path, {})
    with pytest.raises(SystemExit):
        main([str(src)])


def test_leftovers():
    assert leftovers(b"abc /Users/x def") == ["/Users/"]
    assert leftovers(b"nothing here") == []
