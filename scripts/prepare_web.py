"""ブラウザだけで検出するための準備 (web-camera/vendor/ を作る)。

    python scripts/prepare_web.py

- ONNX Runtime Web (MIT) を jsDelivr から取得する。バージョンとハッシュは固定。
  実行時に外部の CDN は使わない (映像を端末の外に出さないため、配信元に置いたものだけを読む)。
- モデルを置き、クラス名を model.json に書き出す (ブラウザは ONNX のメタデータを読めないため)。
  既定は、GitHub の Releases に公開した poop-overhead v1 (ハッシュを固定して取得)。
  --model で、手元のモデル (src/poopcam/models/poop.onnx など) を使える。
- vendor/ は 30MB を超えるので Git には入れない (.gitignore 済み)。
  静的ホスティングに載せる前に実行する。
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import http.client
import json
import shutil
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "web-camera" / "vendor"
# 公開版の既定のモデル: 高い所に置いた 4K のカメラ向けに追加学習したもの。一般の写真でも、
# 同梱の poop.onnx と同じくらい見つける (docs/decisions.md)。高い所に置いた 4K のカメラの映像は、
# タイルに分けて検出する
RELEASE_MODEL_URL = (
    "https://github.com/hidezoh/poopcam/releases/download/poop-overhead-v1/poop-overhead.onnx"
)
RELEASE_MODEL_SHA256 = "1dff294f35c97038045c41cd033d449bac20258c53ffbabbf7d9c5a1b80f18a5"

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


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def download(url: str, dest: Path, digest: str, retries: int = 4) -> None:
    """取得してハッシュを確かめる。通信が途中で切れることがあるので、一致しなければ数回やり直す。"""
    tmp = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(url, timeout=120) as res, tmp.open("wb") as f:
                shutil.copyfileobj(res, f)
            if sha256(tmp) == digest:
                tmp.replace(dest)
                return
            reason = "ハッシュが一致しません"
        except (OSError, http.client.HTTPException) as e:
            reason = f"通信エラー: {e}"
        print(f"    {dest.name}: {reason} ({attempt}/{retries})")
    tmp.unlink(missing_ok=True)
    raise SystemExit(
        f"{dest.name} を取得できませんでした (通信が不安定か、配信元のファイルが変わっています)"
    )


def fetch_ort() -> None:
    out = VENDOR / "ort"
    out.mkdir(parents=True, exist_ok=True)
    for name, digest in ORT_FILES.items():
        dest = out / name
        if dest.exists() and sha256(dest) == digest:
            print(f"  済み  {name}")
            continue
        print(f"  取得  {name}")
        download(ORT_BASE + name, dest, digest)


def fetch_release_model() -> Path:
    """公開したモデルを vendor/ に取得し、ハッシュを確かめる (すでに同じものがあれば取得しない)。"""
    VENDOR.mkdir(parents=True, exist_ok=True)
    dest = VENDOR / "model.onnx"
    if dest.exists() and sha256(dest) == RELEASE_MODEL_SHA256:
        print("  済み  poop-overhead.onnx")
    else:
        print("  取得  poop-overhead.onnx")
        download(RELEASE_MODEL_URL, dest, RELEASE_MODEL_SHA256)
    return dest


def class_names(model: Path) -> list[str]:
    import onnxruntime as ort

    meta = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"]).get_modelmeta()
    names = ast.literal_eval(meta.custom_metadata_map["names"])
    return [names[i] for i in sorted(names)]


def main() -> None:
    p = argparse.ArgumentParser(description="ブラウザ検出用の vendor/ を用意する")
    p.add_argument("--model", type=Path, default=None,
                   help="手元のモデル (省略すると、公開した poop-overhead v1 を取得する)")
    p.add_argument("--target", nargs="+", default=["Poop"], help="知らせる対象にするクラス")
    args = p.parse_args()

    print(f"ONNX Runtime Web {ORT_VERSION}")
    fetch_ort()

    if args.model is None:
        print("モデル (GitHub の Releases の poop-overhead v1)")
        model = fetch_release_model()
    else:
        model = args.model
    names = class_names(model)
    unknown = set(args.target) - set(names)
    if unknown:
        raise SystemExit(f"モデルにないクラスです: {sorted(unknown)} (あるのは {names})")
    VENDOR.mkdir(parents=True, exist_ok=True)
    if model != VENDOR / "model.onnx":
        shutil.copy2(model, VENDOR / "model.onnx")
    (VENDOR / "model.json").write_text(
        json.dumps({"names": names, "target_classes": args.target}, ensure_ascii=False, indent=2)
        + "\n",
        encoding="utf-8",
    )
    label = "poop-overhead v1 (Releases)" if args.model is None else model.name
    print(f"モデル {label} → {VENDOR / 'model.onnx'}  クラス {names}  対象 {args.target}")


if __name__ == "__main__":
    main()
