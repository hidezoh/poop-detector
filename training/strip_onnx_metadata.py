"""ONNX モデルのメタデータから、学習した環境のパス (ユーザー名など) を消す。

    python training/strip_onnx_metadata.py poop-tapo.onnx -o poop-tapo.clean.onnx
    python training/strip_onnx_metadata.py poop-tapo.onnx --in-place

ultralytics がエクスポートした ONNX には、学習したときのファイルの場所 (例: /Users/<ユーザー名>/...)
が description に入る。モデルを公開する前に、このスクリプトで消す。
絶対パスは、最後の名前 (ファイル名) だけにする。クラス名 (names) など、detector.py が読む
メタデータはそのまま残す。消したあとも、ファイル全体にパスらしい文字列が残っていないかを確かめ、
残っていれば書き出さずに終了コード 1 で終わる。

onnx パッケージだけで動く (ultralytics も PyTorch も要らない)。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
from pathlib import Path

import onnx

# 絶対パス (macOS / Linux / Windows)。空白・引用符・括弧の手前までを 1 つのパスとして扱う。
# 先頭の (?<!...) で、URL の一部を取り違えないようにする
# (https:// の s:/ をドライブ文字と、https://host/home/x の /home/ をパスの始まりと見ない)
ABS_PATH = re.compile(
    r"(?<![A-Za-z0-9_.\-/~])"
    r"(?:/(?:Users|home|root|private|var|tmp|opt|mnt|Volumes)/|[A-Za-z]:[\\/](?![\\/]))"
    r"[^\s'\",)\]}]+"
)
# 消したあとも残っていたら、書き出さない文字列
LEFTOVERS = (b"/Users/", b"/home/", b"/Volumes/", b"C:\\Users", b"C:/Users")


def scrub(text: str) -> str:
    """文字列の中の絶対パスを、最後の名前 (ファイル名) だけにする。"""
    def last_name(m: re.Match[str]) -> str:
        return re.split(r"[\\/]", m.group(0).rstrip("\\/"))[-1]

    return ABS_PATH.sub(last_name, text)


def strip_metadata(model: onnx.ModelProto) -> list[str]:
    """model のメタデータ・説明文を書き換えて、変えた項目の名前を返す。"""
    changed: list[str] = []
    for prop in model.metadata_props:
        new = scrub(prop.value)
        if new != prop.value:
            prop.value = new
            changed.append(prop.key)
    for owner, label in ((model, "doc_string"), (model.graph, "graph.doc_string")):
        new = scrub(owner.doc_string)
        if new != owner.doc_string:
            owner.doc_string = new
            changed.append(label)
    return changed


def leftovers(data: bytes) -> list[str]:
    """data (ONNX ファイルの中身) に残っている、パスらしい文字列。"""
    return [needle.decode() for needle in LEFTOVERS if needle in data]


def write_atomic(path: Path, data: bytes) -> None:
    """途中で失敗しても、元のファイルが壊れないように、一時ファイルに書いてから置き換える。"""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="ONNX のメタデータから、学習した環境のパスを消す")
    p.add_argument("model", type=Path, help="入力の ONNX ファイル")
    target = p.add_mutually_exclusive_group(required=True)
    target.add_argument("-o", "--output", type=Path, help="書き出す ONNX ファイル")
    target.add_argument("--in-place", action="store_true", help="入力のファイルを書き換える")
    args = p.parse_args(argv)

    model = onnx.load(str(args.model))  # 1 ファイルにまとまったモデル (外部データなし) が前提
    changed = strip_metadata(model)
    onnx.checker.check_model(model)
    data = model.SerializeToString()

    remaining = leftovers(data)
    if remaining:
        print(f"エラー: メタデータ以外に、パスらしい文字列が残っています: {remaining}\n"
              "書き出しません。モデルを作り直すか、残っている場所を確かめてください。",
              file=sys.stderr)
        return 1

    out = args.model if args.in_place else args.output
    write_atomic(out, data)
    if changed:
        print(f"消した項目: {', '.join(changed)}")
    else:
        print("パスは見つかりませんでした (変更なし)")
    print(f"書き出しました: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
