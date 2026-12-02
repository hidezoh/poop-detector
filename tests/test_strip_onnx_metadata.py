"""training/strip_onnx_metadata.py のテスト。

小さな ONNX を作って確かめる (ultralytics は使わない)。
同梱の poop.onnx に、パスがないことも確かめる。
"""

import os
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
    "https://home/guide",                     # ホスト名が home (Codex の指摘)
    "https://example.com//home/guide",        # URL の中の // (Codex の指摘)
])
def test_scrub_leaves_urls_alone(text):
    assert scrub(text) == text


@pytest.mark.parametrize("text,expected", [
    ("file:///Users/alice/x.yaml", "file://x.yaml"),
    ("see FILE:///home/bob/a/b.yaml now", "see FILE://b.yaml now"),
    ("file:///home/Alice Smith", "file://<path>"),
])
def test_scrub_removes_paths_inside_file_urls(text, expected):
    assert scrub(text) == expected


def test_scrub_removes_the_local_path_in_a_file_url():
    # file:///Users/... は、ローカルのパスそのもの
    assert scrub("file:///Users/alice/x.yaml") == "file://x.yaml"


def test_scrub_never_keeps_the_user_name_even_if_the_path_has_spaces():
    out = scrub("/Users/alice/dev/Dog Poop.v2i/data.yaml")
    assert "alice" not in out and "/Users" not in out


@pytest.mark.parametrize("text,expected", [
    # ユーザー名に空白があっても、名前を丸ごと消す (Codex の指摘)
    ("trained on /Users/Alice Smith/dev/data.yaml", "trained on data.yaml"),
    (r"C:\Users\Alice Smith\dev\data.yaml", "data.yaml"),
    (r"C:\Documents and Settings\Alice Smith\x.yaml", "x.yaml"),
    ("/home/Alice Smith", "<path>"),                     # 名前だけのパスは、名前も残さない
    ("/Users/Alice Smith/Dog Poop/data.yaml", "Dog Poop/data.yaml"),
])
def test_scrub_removes_user_names_with_spaces(text, expected):
    assert scrub(text) == expected
    assert "Alice" not in scrub(text) and "Smith" not in scrub(text)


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


@pytest.mark.parametrize("node_name", [
    "/Users/alice/secret/node",
    "/root/alice/private/node",            # 消すときに認めている形は、最後の確認でも見つける
    r"D:\Users\alice\secret\node",         # (Codex の指摘。前は 5 種類しか見ていなかった)
    "/home/Alice Smith/node",
])
def test_refuses_to_write_when_a_path_remains_outside_the_metadata(tmp_path, capsys, node_name):
    # ノード名のように、メタデータ以外の場所に残ったパスは、書き換えずに止める
    src = save(tmp_path, {"description": DESCRIPTION}, node_name=node_name)
    out = tmp_path / "out.onnx"
    assert main([str(src), "-o", str(out)]) == 1
    assert not out.exists()
    err = capsys.readouterr().err
    assert "NodeProto.name" in err and "alice" not in err.lower()   # 値 (ユーザー名) は出さない


def test_urls_that_are_kept_do_not_block_writing(tmp_path):
    # 正しく残した URL を、最後の確認がパスと取り違えて止めない (Codex の指摘)
    urls = {"docs": "https://example.com/home/guide", "license": "see https://h/Users/page"}
    src = save(tmp_path, urls)
    out = tmp_path / "out.onnx"
    assert main([str(src), "-o", str(out)]) == 0
    assert props_of(out) == urls


def test_creates_the_output_folder(tmp_path):
    # 手順書は dist/ に書き出すが、dist/ は最初はない (Codex の指摘)
    src = save(tmp_path, {"description": DESCRIPTION})
    out = tmp_path / "dist" / "nested" / "clean.onnx"
    assert main([str(src), "-o", str(out)]) == 0
    assert out.exists()


def test_either_output_or_in_place_is_required(tmp_path):
    src = save(tmp_path, {})
    with pytest.raises(SystemExit):
        main([str(src)])


def test_leftovers_reports_the_field_and_ignores_urls():
    assert leftovers(make_model({"description": "clean"}, node_name="/tmp/x/node")) == \
        ["onnx.NodeProto.name"]
    assert leftovers(make_model({"docs": "https://example.com/home/x"})) == []


def test_leftovers_also_scans_the_whole_file():
    # 項目をたどる確認で見ない場所 (ここでは重みのバイト列) に、
    # ユーザー名につながる目印があっても止める
    import numpy as np
    from onnx import numpy_helper

    model = make_model({"description": "clean"})
    weight = numpy_helper.from_array(np.frombuffer(b"/Users/alice/xx.", dtype=np.float32),
                                     name="w")
    model.graph.initializer.append(weight)
    assert leftovers(model) == ["(ファイル全体のどこか)"]


@pytest.mark.parametrize("value", [
    "foo_/Users/alice/x.yaml",       # 手前に _ があるので、消すときにはパスと見ない
    "run-/home/bob/x.yaml",          # 手前に - がある
])
def test_the_final_check_is_stricter_than_scrub(tmp_path, value):
    # 消すときに取りこぼした形でも、最後の確認で止める (自動のセキュリティレビューの指摘)
    assert scrub(value) == value     # 消すときには取りこぼす形であること
    src = save(tmp_path, {"description": value})
    out = tmp_path / "out.onnx"
    assert main([str(src), "-o", str(out)]) == 1
    assert not out.exists()


def test_scrub_ignores_case_of_the_home_folder():
    assert scrub("trained on /users/alice/dev/data.yaml") == "trained on data.yaml"
    assert scrub(r"c:\users\alice\x.yaml") == "x.yaml"


@pytest.mark.parametrize("mode", [0o644, 0o640])
def test_in_place_keeps_the_file_permissions(tmp_path, mode):
    # 一時ファイル (mkstemp) は 0600 で作られる。そのまま置き換えると、他のユーザーやサーバーが
    # 読めなくなるので、元のファイルの権限を引き継ぐ (#25 で poop.onnx を書き換えたときに気づいた)
    path = save(tmp_path, {"description": DESCRIPTION})
    path.chmod(mode)
    assert main([str(path), "--in-place"]) == 0
    assert path.stat().st_mode & 0o777 == mode


def test_a_new_output_follows_the_umask(tmp_path):
    src = save(tmp_path, {"description": DESCRIPTION})
    out = tmp_path / "clean.onnx"
    umask = os.umask(0o022)
    try:
        assert main([str(src), "-o", str(out)]) == 0
    finally:
        os.umask(umask)
    assert out.stat().st_mode & 0o777 == 0o644


def test_the_bundled_model_has_no_local_paths():
    # 同梱の poop.onnx (公開リポジトリに入っている) に、学習した環境のパスが戻らないようにする (#25)
    path = Path(__file__).resolve().parents[1] / "src" / "poopcam" / "models" / "poop.onnx"
    model = onnx.load(str(path))
    assert leftovers(model) == []
    props = {p.key: p.value for p in model.metadata_props}
    assert props["description"] == "Ultralytics best model trained on data.resolved.yaml"
    assert props["names"] == "{0: 'Home', 1: 'Poop'}"      # detector.py が読むクラス名は残す
