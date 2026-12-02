"""新しいモデルのセッションの作成が、推論と重なったときの影響を測る (MODEL_UPDATE=auto、#39)。

ラズパイモード (poopcam) は、メインループで推論を続けながら、別のスレッドで新しいモデルの
セッションを作り、できたらコマの切れ目で差し替える。ここでは、
- 推論だけ (基準)
- 推論しながら、別のスレッドでセッションを作り続ける (いちばん重なったとき)
の 2 つで、1 回の検出にかかる時間を比べる。セッションの作成・SHA-256 の計算にかかる時間も出す。
結果は docs/decisions.md の「新しいモデルのセッションの作成と、推論が重なったとき」に書く。

使い方 (ラズパイでも、リポジトリの中で):
    python scripts/measure_model_swap.py      # 同梱の poop.onnx、NUM_THREADS=4、タイルなし
    python scripts/measure_model_swap.py --tiles 4x2 --seconds 20
"""

from __future__ import annotations

import argparse
import statistics
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from poopcam.config import Settings  # noqa: E402
from poopcam.main import build_detector  # noqa: E402
from poopcam.model_manifest import file_sha256  # noqa: E402


def summary(name: str, ms: list[float]) -> None:
    xs = sorted(ms)
    p95 = xs[min(len(xs) - 1, int(len(xs) * 0.95))]
    print(f"{name}: {len(xs)} 回、中央値 {statistics.median(xs):.1f} ms、p95 {p95:.1f} ms、"
          f"最大 {xs[-1]:.1f} ms", flush=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", type=Path, default=ROOT / "src/poopcam/models/poop.onnx")
    parser.add_argument("--threads", type=int, default=4, help="NUM_THREADS")
    parser.add_argument("--tiles", default="1x1", help="タイルの分け方 (例: 4x2)")
    parser.add_argument("--seconds", type=float, default=10.0, help="それぞれ測る秒数")
    args = parser.parse_args(argv)
    cols, rows = (int(n) for n in args.tiles.split("x"))
    s = Settings(_env_file=None, model_path=args.model, target_classes=["Poop"],
                 num_threads=args.threads, detect_tile_cols=cols, detect_tile_rows=rows)
    frame = (np.random.default_rng(0).random((720, 1280, 3)) * 255).astype(np.uint8)

    def timed(fn) -> float:
        started = time.perf_counter()
        fn()
        return (time.perf_counter() - started) * 1000

    def infer(seconds: float) -> list[float]:
        out: list[float] = []
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            out.append(timed(lambda: detector.detect(frame)))
        return out

    print(f"モデル {args.model.name}、NUM_THREADS={args.threads}、タイル {cols}x{rows}、"
          "画像 1280x720", flush=True)
    summary("SHA-256 の計算", [timed(lambda: file_sha256(args.model)) for _ in range(3)])
    detector = build_detector(s)
    for _ in range(3):
        detector.detect(frame)  # 温める
    summary("セッションの作成 (単独)", [timed(lambda: build_detector(s)) for _ in range(5)])
    fresh = [build_detector(s) for _ in range(3)]
    summary("作った直後の 1 回目の推論", [timed(lambda d=d: d.detect(frame)) for d in fresh])
    base = infer(args.seconds)
    summary("推論 (基準)", base)

    stop = threading.Event()
    created: list[float] = []

    def create_sessions() -> None:
        while not stop.is_set():
            created.append(timed(lambda: build_detector(s)))

    thread = threading.Thread(target=create_sessions)
    thread.start()
    try:
        overlapped = infer(args.seconds)
    finally:
        stop.set()
        thread.join()
    summary("推論 (セッションの作成と重ねる)", overlapped)
    summary("セッションの作成 (推論と重ねる)", created)
    ratio = statistics.median(overlapped) / statistics.median(base)
    print(f"推論の中央値: {ratio:.2f} 倍", flush=True)


if __name__ == "__main__":
    main()
