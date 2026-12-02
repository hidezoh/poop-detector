"""ブラウザだけで検出するための準備 (web-camera/vendor/ を作る)。

    python scripts/prepare_web.py

- ONNX Runtime Web (MIT) を jsDelivr から取得する。バージョンとハッシュは固定。
  実行時に外部の CDN は使わない (映像を端末の外に出さないため、配信元に置いたものだけを読む)。
- モデルは、一覧ファイル models/latest.json に書いた版 (「最新のモデル」) を GitHub の Releases から
  取得し、SHA-256 と大きさを確かめる。クラス名も一覧ファイルから読む (onnxruntime がなくても動く。
  あれば、ONNX のメタデータのクラス名と同じかも確かめる)。
  --model で、手元のモデル (src/poopcam/models/poop.onnx など) を使える (クラス名は ONNX から読む)。
- model.json に、クラス名・知らせる対象と、モデルの名前・版・表示名・SHA-256 を書き出す
  (ブラウザは ONNX のメタデータを読めず、版も見分けられないため。書式は docs/publish-model.md)。
- vendor/ は 30MB を超えるので Git には入れない (.gitignore 済み)。
  静的ホスティングに載せる前に実行する。
"""

from __future__ import annotations

import argparse
import ast
import json
import logging
import shutil
import sys
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parents[1]
# パッケージを入れていない環境 (GitHub Actions など) でも、一覧ファイルを読む処理を使えるようにする
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from poopcam.model_manifest import (  # noqa: E402
    DownloadError,
    ManifestError,
    ModelManifest,
    download,
    file_sha256,
    load_manifest,
)

VENDOR = ROOT / "web-camera" / "vendor"
# 「最新のモデル」を決める一覧ファイル。新しい版は、このファイルを PR で更新して配る
MANIFEST = ROOT / "models" / "latest.json"
# --model で手元のモデルを使うときの、知らせる対象の既定
LOCAL_DEFAULT_TARGET = ["Poop"]

ORT_VERSION = "1.22.0"
ORT_BASE = f"https://cdn.jsdelivr.net/npm/onnxruntime-web@{ORT_VERSION}/dist/"
# ファイル名 → SHA-256。WebGPU 版 (GPU がある端末) と WebAssembly 版 (それ以外) の両方を置く
ORT_FILES = {
    "ort.webgpu.min.mjs": "e131e81c9324807e1e6f9103e8f8e936112827dcc9993cde9407a333b1f07ae0",  # noqa: E501
    "ort-wasm-simd-threaded.jsep.mjs": "1cbcba8f2c769c1eecbab66a1b1e55ef11704515bf4306373e3db3c37cf6dcd8",  # noqa: E501
    "ort-wasm-simd-threaded.jsep.wasm": "b45970d0632383a057c27ca5b660b216f8e00c17cf8db9f6207b5e4abc839368",  # noqa: E501
    "ort.wasm.min.mjs": "6ef726f355b791129f7ddf3f62e7877a16b9b777abe87004b8ab306e6b9cf265",  # noqa: E501
    "ort-wasm-simd-threaded.mjs": "30dd851d9c00622940500f71ddd2ff8820c5cb65270816080175b958705385a8",  # noqa: E501
    "ort-wasm-simd-threaded.wasm": "71aef04959c5c1b6de461b6538e2058e306610034a85aad2742d0c7fd4533fe4",  # noqa: E501
}


def fetch_ort(vendor: Path, session: requests.Session) -> None:
    out = vendor / "ort"
    out.mkdir(parents=True, exist_ok=True)
    for name, digest in ORT_FILES.items():
        dest = out / name
        if dest.exists() and file_sha256(dest) == digest:
            print(f"  済み  {name}")
            continue
        print(f"  取得  {name}")
        download(ORT_BASE + name, dest, digest, session=session)


def fetch_release_model(vendor: Path, manifest: ModelManifest, session: requests.Session) -> Path:
    """一覧ファイルの版を取得し、そのファイルを返す。

    vendor/model.onnx がすでに同じ版なら、取得せずにそれを返す。違えば vendor/model.onnx.new に
    取得する (確かめ終わるまで、今の model.onnx を置き換えない)。
    """
    dest = vendor / "model.onnx"
    file_name = manifest.url.rsplit("/", 1)[-1]
    if dest.exists() and file_sha256(dest) == manifest.sha256:
        print(f"  済み  {file_name}")
        return dest
    print(f"  取得  {file_name}")
    staged = vendor / "model.onnx.new"
    download(manifest.url, staged, manifest.sha256, size=manifest.size, session=session)
    return staged


def class_names(model: Path) -> list[str] | None:
    """ONNX のメタデータからクラス名を読む。onnxruntime がなければ None。"""
    try:
        import onnxruntime as ort
    except ImportError:
        return None
    meta = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"]).get_modelmeta()
    names = ast.literal_eval(meta.custom_metadata_map["names"])
    return [names[i] for i in sorted(names)]


def check_targets(targets: list[str], names: list[str]) -> None:
    unknown = set(targets) - set(names)
    if unknown:
        raise SystemExit(f"モデルにないクラスです: {sorted(unknown)} (あるのは {names})")


def check_onnx_names(model: Path, names: list[str]) -> None:
    """一覧ファイルの names が ONNX のクラス名と同じかを確かめる (onnxruntime がなければ飛ばす)。"""
    onnx_names = class_names(model)
    if onnx_names is None:
        print("  onnxruntime がないので、ONNX のクラス名との照合は飛ばします")
    elif onnx_names != names:
        raise SystemExit(
            f"一覧ファイルの names {names} が、モデルのクラス名 {onnx_names} と違います"
        )


def write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def prepare_model(
    vendor: Path,
    *,
    manifest_path: Path = MANIFEST,
    model: Path | None = None,
    target: list[str] | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """vendor/model.onnx と vendor/model.json を作り、model.json に書いた中身を返す。

    model を省略すると、一覧ファイルの版を取得する。target を省略すると、一覧ファイルの
    target_classes (手元のモデルでは Poop) にする。
    """
    vendor.mkdir(parents=True, exist_ok=True)
    dest = vendor / "model.onnx"
    if model is None:
        manifest = load_manifest(manifest_path)
        print(f"モデル {manifest.name} v{manifest.version} ({manifest.label}。一覧ファイル "
              f"{manifest_path.name})")
        names = list(manifest.names)
        targets = target or list(manifest.target_classes)
        check_targets(targets, names)  # 取得する前に断る
        fetched = fetch_release_model(vendor, manifest, session or requests.Session())
        try:
            check_onnx_names(fetched, names)
            if fetched != dest:
                fetched.replace(dest)
        finally:
            # 確かめられなかったときは、今の model.onnx と model.json をそのまま残す
            if fetched != dest:
                fetched.unlink(missing_ok=True)
        info = {
            "names": names,
            "target_classes": targets,
            "source": "release",
            "name": manifest.name,
            "version": manifest.version,
            "label": manifest.label,
            "sha256": manifest.sha256,
            "recommended": manifest.recommended,
        }
    else:
        names = class_names(model)
        if names is None:
            raise SystemExit("--model のクラス名を読むには onnxruntime が要ります")
        targets = target or LOCAL_DEFAULT_TARGET
        check_targets(targets, names)
        if model.resolve() != dest.resolve():
            shutil.copy2(model, dest)
        # 手元のモデルは一覧ファイルにないので、名前・版・表示名を持たない (パスも書かない)
        info = {
            "names": names,
            "target_classes": targets,
            "source": "local",
            "name": None,
            "version": None,
            "label": None,
            "sha256": file_sha256(dest),
            "recommended": None,
        }
    write_json(vendor / "model.json", info)
    return info


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="ブラウザ検出用の vendor/ を用意する")
    p.add_argument("--model", type=Path, default=None,
                   help="手元のモデル (省略すると、一覧ファイルの版を Releases から取得する)")
    p.add_argument("--manifest", type=Path, default=MANIFEST,
                   help="一覧ファイル (省略すると models/latest.json)")
    p.add_argument("--target", nargs="+", default=None,
                   help="知らせる対象にするクラス (省略すると一覧ファイルの target_classes。"
                        "--model のときは Poop)")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="    %(message)s")

    session = requests.Session()
    try:
        print(f"ONNX Runtime Web {ORT_VERSION}")
        fetch_ort(VENDOR, session)
        info = prepare_model(VENDOR, manifest_path=args.manifest, model=args.model,
                             target=args.target, session=session)
    except (ManifestError, DownloadError) as e:
        raise SystemExit(str(e)) from e
    label = (f"{info['name']} v{info['version']} (Releases)" if info["source"] == "release"
             else args.model.name)
    print(f"モデル {label} → {VENDOR / 'model.onnx'}  クラス {info['names']}  "
          f"対象 {info['target_classes']}")


if __name__ == "__main__":
    main()
