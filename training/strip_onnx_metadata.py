"""ONNX モデルのメタデータから、学習した環境のパス (ユーザー名など) を消す。

    python training/strip_onnx_metadata.py poop-overhead.onnx -o poop-overhead.clean.onnx
    python training/strip_onnx_metadata.py poop-overhead.onnx --in-place

ultralytics がエクスポートした ONNX には、学習したときのファイルの場所 (例: /Users/<ユーザー名>/...)
が description に入る。モデルを公開する前に、このスクリプトで消す。
絶対パスは、最後の名前 (ファイル名) だけにする。ホームフォルダ (/Users/<名前> など) の名前は、
空白が入っていても丸ごと消す。クラス名 (names) など、detector.py が読むメタデータはそのまま残す。
消したあとは、消すときより厳しい判定で、モデルの中のすべての文字列 (ノード名なども) と、
書き出すバイト列全体を確かめ、パスが残っていれば書き出さずに終了コード 1 で終わる。

onnx パッケージだけで動く (ultralytics も PyTorch も要らない)。
"""

from __future__ import annotations

import argparse
import os
import re
import stat
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import onnx
from google.protobuf.message import Message

# パスの始まりの手前に来てはいけない文字。URL の一部をパスと取り違えないため
# (https:// の s:/ をドライブ文字と、https://host/home/x・https://home/x・https://h//home/x の
# /home/ をパスの始まりと見ない)。file:///Users/... は、scrub() が別に扱う
_START = r"(?<![A-Za-z0-9_.\-/~])"
# ホームフォルダ。名前に空白が入っていても、次の区切り (/ か \) までを名前として丸ごと扱う
_HOME = (r"(?:/(?:Users|home)/|[A-Za-z]:[\\/](?:Users|Documents and Settings)[\\/])"
         r"[^\\/\r\n'\"]+")
# そのほかの絶対パスの始まり (macOS / Linux / Windows のドライブ)
_OTHER = r"(?:/(?:root|private|var|tmp|opt|mnt|Volumes)/|[A-Za-z]:[\\/](?![\\/]))"
# パスの続き。空白・引用符・括弧の手前まで
_REST = r"[^\s'\",)\]}]*"
ABS_PATH = re.compile(
    rf"{_START}(?:(?P<home>{_HOME})(?P<after>[\\/]{_REST})?|{_OTHER}{_REST})", re.IGNORECASE)
# file:// の URL (直後にパスが続くもの)。直後に目印を入れて、そこからパスとして判定させる
FILE_URL = re.compile(r"(?<![A-Za-z0-9+.\-])file://(?=/)", re.IGNORECASE)
_FILE_MARK = "﷐"  # 文字として使われない符号位置

# ---- 最後の確認 (消すときより厳しくする。取りこぼしを書き出さないため) ----
# URL (https:// など。ローカルのパスを指す file:// は除く) の部分だけは、パスの確認から外す
_URL = r"(?<![a-z0-9+.\-])(?!file:)[a-z][a-z0-9+.\-]*://[^\s'\"<>)\]}]*"
URL_IN_TEXT = re.compile(_URL, re.IGNORECASE)
URL_IN_BYTES = re.compile(_URL.encode(), re.IGNORECASE)
# パスの目印。手前の文字に関係なく、大文字・小文字も区別せずに探す
STRICT_PATH = re.compile(
    r"/(?:users|home|root|private|var|tmp|opt|mnt|volumes)/|(?<![a-z0-9])[a-z]:[\\/]"
    r"|\\users\\|documents and settings", re.IGNORECASE)
# 書き出すバイト列全体 (重みの数値も含む) で探す、ユーザー名につながる目印。
# 7 文字以上なので、重みの数値が偶然これと同じ並びになることは、まずない
USER_MARKERS = (b"/users/", b"/home/", b"/volumes/", b"\\users\\", b"documents and settings")


def _last_name(path: str) -> str:
    return re.split(r"[\\/]", path.rstrip("\\/"))[-1]


def scrub(text: str) -> str:
    """文字列の中の絶対パスを、最後の名前 (ファイル名) だけにする。

    ホームフォルダの名前 (ユーザー名) は残さない。
    """
    def replace(m: re.Match[str]) -> str:
        if m.group("home") is not None:
            after = (m.group("after") or "").strip("\\/")
            return _last_name(after) if after else "<path>"  # /Users/<名前> だけなら名前も残さない
        return _last_name(m.group(0))

    # file:///Users/... の中は、ローカルのパスそのものなので消す。ほかの URL の中は消さない
    marked = FILE_URL.sub(lambda m: m.group(0) + _FILE_MARK, text)
    return ABS_PATH.sub(replace, marked).replace(_FILE_MARK, "")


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


def strings_in(message: Message) -> Iterator[tuple[str, str]]:
    """モデルの中のすべての文字列 (項目の名前, 値)。

    重みの数値 (raw_data) は文字列ではないので除く。
    """
    for field, value in message.ListFields():
        repeated = getattr(field, "is_repeated", None)
        if repeated is None:  # 古い protobuf
            repeated = field.label == field.LABEL_REPEATED
        for item in value if repeated else [value]:
            if field.type == field.TYPE_MESSAGE:
                yield from strings_in(item)
            elif field.type == field.TYPE_STRING:
                yield field.full_name, item
            elif field.type == field.TYPE_BYTES and field.name != "raw_data":
                yield field.full_name, item.decode("utf-8", "replace")


def leftovers(model: onnx.ModelProto) -> list[str]:
    """消したあとも、パスらしい文字列が残っている項目の名前。

    消すときより厳しく判定する (手前の文字や大文字・小文字に関係なく探す。URL の部分だけは除く)。
    消すときの判定で取りこぼした形も、ここで止める。項目をたどるのとは別に、書き出すバイト列全体も
    ユーザー名につながる目印で探す (たどれない項目に残っていても止めるため)。
    """
    found = {name for name, text in strings_in(model)
             if STRICT_PATH.search(URL_IN_TEXT.sub(" ", text))}
    data = URL_IN_BYTES.sub(b" ", model.SerializeToString()).lower()
    if not found and any(marker in data for marker in USER_MARKERS):
        found.add("(ファイル全体のどこか)")
    return sorted(found)


def _file_mode(path: Path) -> int:
    """書き出すファイルの権限。

    置き換えるときは元のファイルと同じにし、新しく作るときは umask に従う。
    """
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        umask = os.umask(0)  # 今の umask は、設定し直さないと読めない
        os.umask(umask)
        return 0o666 & ~umask


def write_atomic(path: Path, data: bytes) -> None:
    """途中で失敗しても、元のファイルが壊れないように、一時ファイルに書いてから置き換える。

    一時ファイルは 0600 で作られるので、置き換える前に、ふつうに書いたときと同じ権限にする。
    """
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, _file_mode(path))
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

    remaining = leftovers(model)
    if remaining:
        # 値そのものはパス (ユーザー名) を含むので出さず、項目の名前だけを出す
        print(f"エラー: メタデータ以外の場所に、パスらしい文字列が残っています: {remaining}\n"
              "書き出しません。モデルを作り直すか、残っている場所を確かめてください。",
              file=sys.stderr)
        return 1

    out = args.model if args.in_place else args.output
    out.parent.mkdir(parents=True, exist_ok=True)  # dist/ などが、まだないことがある
    write_atomic(out, model.SerializeToString())
    if changed:
        print(f"消した項目: {', '.join(changed)}")
    else:
        print("パスは見つかりませんでした (変更なし)")
    print(f"書き出しました: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
