"""固定カメラの動画から、タイル単位の学習データを作り、モデルを評価する。

高解像度 (4K など) の映像の中の小さなフンは、画像全体を 640px に縮めると見つからない。
推論と同じタイル (DETECT_TILE_COLS / ROWS) に切り出した画像で学習すると、見つけられるようになる。

カメラもフンも動かないので、枠を付ける作業は、動画ごとに 1 回で済む。
  1. candidates: フンの候補を探す (動画の中央値の画像には、動く犬が写らず、動かないものだけが残る)
  2. 設定ファイル (YAML) に、フンの枠 (動画の原寸の座標) を書く
  3. check: コマごとに「フンが見えているか」の判定を確かめる (犬が重なったコマは使わない)
  4. build: 推論と同じタイルに切り出して、YOLO 形式の画像とラベルを書き出す
  5. evaluate: 学習に使っていない動画で、モデルの見逃しと誤検出を数える

    python training/video_tiles.py candidates VIDEO --out DIR
    python training/video_tiles.py check   CONFIG --out DIR
    python training/video_tiles.py build   CONFIG --out DIR
    python training/video_tiles.py evaluate CONFIG --models 今=poop.onnx 追加学習=poop-overhead.onnx

設定ファイルの書き方は training/video_tiles.example.yaml。
映像や、そこから作った画像・ラベルは、家の中が写るので公開しない
(training/dataset/ は Git の管理外)。

長い動画でもメモリを使い切らないよう、コマは溜めずに 1 つずつ処理する (動画を 2 回読む。
1 回目でフンの周りの参照を作り、2 回目で判定・書き出し・評価をする)。4K のコマは 1 枚約 25MB。
"""

from __future__ import annotations

import argparse
import math
import random
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import yaml

from poopcam.detector import Detector, TiledDetector, tile_windows

Box = tuple[int, int, int, int]
SPLITS = ("train", "val", "test")


# ---------------------------------------------------------------- 設定


@dataclass(frozen=True)
class Obj:
    """動画の中の、動かないフン 1 個。box は動画の原寸の座標 (左, 上, 右, 下)。"""

    name: str
    box: Box
    ref_from: float = 0.0  # 参照画像 (フンが写っている状態) を作るのに使う区間の始まり (秒)


@dataclass(frozen=True)
class Video:
    name: str
    path: Path
    split: str
    every_ms: float
    objects: tuple[Obj, ...]
    ignore: tuple[Box, ...]  # フンか分からない場所。ここを含むタイルは使わない


@dataclass(frozen=True)
class Config:
    videos: tuple[Video, ...]
    layouts: tuple[tuple[int, int], ...] = ((3, 2), (4, 3))
    overlap: float = 0.2
    class_id: int = 1
    names: tuple[str, ...] = ("Home", "Poop")
    visible_diff: float = 10.0  # 参照との差がこれ以下なら「見えている」
    inside: float = 0.6  # 枠の 6 割以上がタイルに入っていれば、そのタイルのフンとして数える
    negative_keep: float = 0.3  # 学習用の、フンのないタイルを残す割合
    pad: int = 12  # 見えているかの判定で、枠のまわりに足す余白 (px)


def _box(value: Any, where: str) -> Box:
    if not (isinstance(value, Sequence) and len(value) == 4
            and all(isinstance(v, int) and not isinstance(v, bool) for v in value)):
        raise ValueError(f"{where}: 枠は整数 4 つ [左, 上, 右, 下] で書いてください: {value!r}")
    x1, y1, x2, y2 = value
    if not (0 <= x1 < x2 and 0 <= y1 < y2):
        raise ValueError(f"{where}: 枠は 0 <= 左 < 右、0 <= 上 < 下 にしてください: {list(value)}")
    return (x1, y1, x2, y2)


def parse_config(data: dict[str, Any], base: Path) -> Config:
    """YAML を読んだ辞書を、検証して Config にする。相対パスは base からのもの。"""
    if not isinstance(data, dict) or not data.get("videos"):
        raise ValueError("設定ファイルに videos がありません")
    names = tuple(str(n) for n in data.get("names", Config.names))
    class_id = int(data.get("class_id", Config.class_id))
    if not 0 <= class_id < len(names):
        raise ValueError(f"class_id ({class_id}) が names ({list(names)}) の範囲外です")
    layouts = tuple((int(c), int(r)) for c, r in data.get("layouts", Config.layouts))
    if any(c < 1 or r < 1 for c, r in layouts):
        raise ValueError("layouts の列数・行数は 1 以上にしてください")
    overlap = float(data.get("overlap", Config.overlap))
    if not 0 <= overlap < 1:
        raise ValueError("overlap は 0 以上 1 未満にしてください")

    videos: list[Video] = []
    for vname, v in data["videos"].items():
        vname = str(vname)
        if not re.fullmatch(r"[\w\-]+", vname):
            raise ValueError(
                f"動画の名前は英数字・_・- だけにしてください (ファイル名に使います): {vname}")
        if any(x.name == vname for x in videos):
            raise ValueError(f"動画の名前が重複しています: {vname}")
        if v.get("split") not in SPLITS:
            raise ValueError(f"{vname}: split は {'/'.join(SPLITS)} のどれかにしてください")
        objects = tuple(
            Obj(str(o["name"]), _box(o["box"], f"{vname}.objects"), float(o.get("ref_from", 0)))
            for o in v.get("objects", [])
        )
        if len({o.name for o in objects}) != len(objects):
            raise ValueError(f"{vname}: objects の name が重複しています")
        path = Path(v["path"])
        videos.append(Video(
            vname, path if path.is_absolute() else base / path, v["split"],
            float(v.get("every_ms", 1000)), objects,
            tuple(_box(b, f"{vname}.ignore") for b in v.get("ignore", [])),
        ))
    return Config(
        tuple(videos), layouts, overlap, class_id, names,
        float(data.get("visible_diff", Config.visible_diff)),
        float(data.get("inside", Config.inside)),
        float(data.get("negative_keep", Config.negative_keep)),
        int(data.get("pad", Config.pad)),
    )


def load_config(path: Path) -> Config:
    return parse_config(yaml.safe_load(path.read_text(encoding="utf-8")), path.resolve().parent)


# ---------------------------------------------------------------- 動画・画像


def iter_frames(path: Path, every_ms: float) -> Iterator[tuple[float, np.ndarray]]:
    """動画から every_ms おきに 1 コマずつ (秒, 画像) を返す。

    コマを溜めないので、長い動画でも使える。
    fps の記録は当てにならないことがあるので、コマの時刻 (CAP_PROP_POS_MSEC) で数える。
    """
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise FileNotFoundError(f"動画を開けません: {path}")
    count, next_ms = 0, 0.0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            t = cap.get(cv2.CAP_PROP_POS_MSEC)
            if t >= next_ms:
                count += 1
                yield t / 1000, frame
                next_ms += every_ms
    finally:
        cap.release()
    if count == 0:
        raise ValueError(f"動画からコマを取り出せません: {path}")


def _keep_evenly(items: list, seen: int, stride: int, item: Any,
                 limit: int | None) -> tuple[list, int]:
    """上限 limit を超えないように、全体から均等に間引いて item を足す。

    (リスト, 間引きの間隔) を返す。
    上限を超えたら 1 つおきに捨てて、間隔を 2 倍にする。残るのは、いつも間隔の倍数番目のもの。
    """
    if seen % stride == 0:
        items.append(item)
        if limit is not None and len(items) > limit:
            items, stride = items[::2], stride * 2
    return items, stride


def sample_frames(path: Path, every_ms: float,
                  max_frames: int | None = None) -> list[tuple[float, np.ndarray]]:
    """動画から every_ms おきに取り出したコマのリスト (中央値の画像など、コマを並べて使うとき用)。

    max_frames を超えるときは、動画の最初だけでなく全体から均等に間引いて、上限以内にする。
    """
    frames: list[tuple[float, np.ndarray]] = []
    stride = 1
    for seen, item in enumerate(iter_frames(path, every_ms)):
        frames, stride = _keep_evenly(frames, seen, stride, item, max_frames)
    return frames


def median_image(frames: list[np.ndarray], band: int = 270) -> np.ndarray:
    """コマの中央値の画像。動くもの (犬) が消え、動かないもの (フン) が残る。"""
    h = frames[0].shape[0]
    out = np.empty_like(frames[0])
    for y in range(0, h, band):  # メモリを抑えるため、行の帯ごとに計算する
        out[y:y + band] = np.median(np.stack([f[y:y + band] for f in frames]), axis=0)
    return out


def find_candidates(img: np.ndarray, top: int = 24) -> list[tuple[Box, float]]:
    """まわりより暗い小さな塊 (フンの候補) を、暗い順に探す。((枠, 暗さ) のリスト)"""
    scale = img.shape[1] / 3840  # しきい値は、4K の画像を基準にした大きさ
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = max(3, int(151 * scale) | 1)
    darker = cv2.blur(gray, (k, k)) - gray
    mask = (darker > 40).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    lo, hi, side_lo, side_hi = 400 * scale**2, 40000 * scale**2, 15 * scale, 450 * scale
    found: list[tuple[Box, float]] = []
    for i in range(1, n):
        x, y, w, h, area = (int(v) for v in stats[i])
        if lo <= area <= hi and side_lo <= w <= side_hi and side_lo <= h <= side_hi:
            found.append(((x, y, x + w, y + h), float(darker[y:y + h, x:x + w].mean())))
    return sorted(found, key=lambda c: -c[1])[:top]


def patch_gray(img: np.ndarray, box: Box, pad: int) -> np.ndarray:
    x1, y1, x2, y2 = box
    h, w = img.shape[:2]
    p = img[max(0, y1 - pad):min(h, y2 + pad), max(0, x1 - pad):min(w, x2 + pad)]
    return cv2.cvtColor(p, cv2.COLOR_BGR2GRAY).astype(np.float32)


def reference_patches(frames: Iterable[tuple[float, np.ndarray]], objects: Sequence[Obj],
                      pad: int, max_refs: int = 200) -> dict[str, np.ndarray]:
    """フンごとの参照 (フンが写っている状態) = ref_from 以降のコマの、枠のまわりの中央値。

    メモリを抑えるため、コマ全体ではなく枠のまわりだけを、最大 max_refs 枚まで均等に間引いて集める。
    """
    kept: dict[str, list[np.ndarray]] = {o.name: [] for o in objects}
    seen = dict.fromkeys(kept, 0)
    stride = dict.fromkeys(kept, 1)
    if objects:  # フンのない動画は、読まなくてよい
        for t, frame in frames:
            for o in objects:
                if t < o.ref_from:
                    continue
                kept[o.name], stride[o.name] = _keep_evenly(
                    kept[o.name], seen[o.name], stride[o.name], patch_gray(frame, o.box, pad),
                    max_refs)
                seen[o.name] += 1
    refs = {}
    for o in objects:
        if not kept[o.name]:
            raise ValueError(f"{o.name}: ref_from ({o.ref_from}s) 以降にコマがありません")
        refs[o.name] = np.median(np.stack(kept[o.name]), axis=0)
    return refs


def frame_diffs(t: float, frame: np.ndarray, objects: Sequence[Obj], refs: dict[str, np.ndarray],
                pad: int) -> dict[str, float]:
    """1 コマの、フンごとの参照との差 (小さいほど、はっきり見えている)。

    犬が重なったコマ・まだフンがないコマは、差が大きくなる。ref_from より前のコマは、画像の差に
    頼らず、必ず「まだない」扱い (inf) にする (濃淡差の小さいフンでは、ないのに差が小さくなるため)。
    """
    return {o.name: math.inf if t < o.ref_from
            else float(np.abs(patch_gray(frame, o.box, pad) - refs[o.name]).mean())
            for o in objects}


def visibility(frames: list[tuple[float, np.ndarray]], obj: Obj, pad: int) -> list[float]:
    """コマのリストの、コマごとの差 (短い動画・確かめる用)。"""
    refs = reference_patches(frames, [obj], pad)
    return [frame_diffs(t, f, [obj], refs, pad)[obj.name] for t, f in frames]


# ---------------------------------------------------------------- タイルとラベル


def overlap_ratio(box: Box, win: Box) -> float:
    """box の面積のうち、win に入っている割合。"""
    x1, y1, x2, y2 = box
    iw = max(0, min(x2, win[2]) - max(x1, win[0]))
    ih = max(0, min(y2, win[3]) - max(y1, win[1]))
    return iw * ih / ((x2 - x1) * (y2 - y1))


def iou(a: Box, b: Box) -> float:
    iw = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    ih = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = iw * ih
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union else 0.0


def window_labels(video: Video, visible: dict[str, bool], win: Box,
                  cfg: Config) -> list[str] | None:
    """タイル win の YOLO ラベル (行のリスト)。ラベルを確信できないタイルは None (使わない)。

    使わないタイル: フンが犬に隠れている・まだない・一部しか入っていない、
    フンか分からない場所 (ignore) を含む。
    """
    wx1, wy1, wx2, wy2 = win
    tw, th = wx2 - wx1, wy2 - wy1
    labels: list[str] = []
    for obj in video.objects:
        r = overlap_ratio(obj.box, win)
        if r == 0:
            continue
        if not visible[obj.name] or r < cfg.inside:
            return None
        x1, y1 = max(obj.box[0], wx1) - wx1, max(obj.box[1], wy1) - wy1
        x2, y2 = min(obj.box[2], wx2) - wx1, min(obj.box[3], wy2) - wy1
        labels.append(f"{cfg.class_id} {(x1 + x2) / 2 / tw:.6f} {(y1 + y2) / 2 / th:.6f} "
                      f"{(x2 - x1) / tw:.6f} {(y2 - y1) / th:.6f}")
    if any(overlap_ratio(z, win) > 0 for z in video.ignore):
        return None
    return labels


def build_dataset(cfg: Config, out: Path, seed: int = 0) -> dict[str, dict[str, int]]:
    """タイルの画像とラベルを out/<split>/{images,labels}/ に書き出す。data.yaml も書く。"""
    existing = [s for s in SPLITS if (out / s).exists()]
    if existing:
        raise FileExistsError(
            f"出力先に {existing} が既にあります。混ざらないように、"
            f"消すか別の場所にしてください: {out}")
    rng = random.Random(seed)
    counts: dict[str, dict[str, int]] = {}
    for video in cfg.videos:
        # 1 回目: 参照を作る。2 回目: コマを 1 つずつ判定して書き出す (コマを溜めない)
        refs = reference_patches(iter_frames(video.path, video.every_ms), video.objects, cfg.pad)
        img_dir, lbl_dir = out / video.split / "images", out / video.split / "labels"
        img_dir.mkdir(parents=True, exist_ok=True)
        lbl_dir.mkdir(parents=True, exist_ok=True)
        c = counts.setdefault(video.name, {"pos": 0, "neg": 0, "skip": 0})
        for k, (t, frame) in enumerate(iter_frames(video.path, video.every_ms)):
            h, w = frame.shape[:2]
            diffs = frame_diffs(t, frame, video.objects, refs, cfg.pad)
            visible = {n: d <= cfg.visible_diff for n, d in diffs.items()}
            for cols, rows in cfg.layouts:
                for wi, win in enumerate(tile_windows(w, h, cols, rows, cfg.overlap)):
                    labels = window_labels(video, visible, win, cfg)
                    if labels is None:
                        c["skip"] += 1
                        continue
                    if not labels and video.split == "train" and rng.random() > cfg.negative_keep:
                        continue  # 学習用の、フンのないタイルは多すぎるので一部だけ使う
                    stem = f"{video.name}_{k:04d}_{cols}x{rows}_{wi}"
                    cv2.imwrite(str(img_dir / f"{stem}.jpg"), frame[win[1]:win[3], win[0]:win[2]],
                                [cv2.IMWRITE_JPEG_QUALITY, 92])
                    (lbl_dir / f"{stem}.txt").write_text(
                        "".join(line + "\n" for line in labels), encoding="utf-8")
                    c["pos" if labels else "neg"] += 1
    splits = {v.split for v in cfg.videos}
    (out / "data.yaml").write_text(yaml.safe_dump({
        # test は学習にも検証にも使わない (evaluate で、動画のまま評価する)
        **{s: str((out / s / "images").resolve()) for s in ("train", "val") if s in splits},
        "names": dict(enumerate(cfg.names)),
    }, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return counts


# ---------------------------------------------------------------- 評価


@dataclass
class Score:
    frames: int
    visible: int  # フンが見えているコマの数
    hits: dict[float, int]  # しきい値ごとの、フンを見つけたコマの数
    false_alarms: dict[float, int]  # しきい値ごとの、フンのない場所の検出の数


def score_videos(video: Video, frames: Iterable[tuple[float, np.ndarray]],
                 refs: dict[str, np.ndarray], detectors: dict[str, Any], cfg: Config,
                 thresholds: Sequence[float] = (0.25, 0.5),
                 min_iou: float = 0.3) -> dict[str, Score]:
    """いくつもの検出器の見逃しと誤検出を、動画を 1 回読むだけで数える (コマを溜めない)。

    見つけた: フンが見えているコマで、フンの枠と IoU が min_iou 以上の検出がある。
    誤検出: どのフンの枠とも重ならず (IoU 0.1 未満)、ignore の場所でもない検出。
    """
    scores = {name: Score(0, 0, dict.fromkeys(thresholds, 0), dict.fromkeys(thresholds, 0))
              for name in detectors}
    for t, frame in frames:
        diffs = frame_diffs(t, frame, video.objects, refs, cfg.pad)
        truth = [o.box for o in video.objects if diffs[o.name] <= cfg.visible_diff]
        for name, detector in detectors.items():
            s = scores[name]
            dets = detector.detect(frame)
            s.frames += 1
            s.visible += bool(truth)
            for th in thresholds:
                kept = [d for d in dets if d.confidence >= th]
                if truth and any(iou(d.box, g) >= min_iou for d in kept for g in truth):
                    s.hits[th] += 1
                s.false_alarms[th] += sum(
                    1 for d in kept
                    if all(iou(d.box, o.box) < 0.1 for o in video.objects)
                    and all(iou(d.box, z) == 0 for z in video.ignore))
    return scores


def score_video(video: Video, frames: Iterable[tuple[float, np.ndarray]],
                refs: dict[str, np.ndarray], detector: Any, cfg: Config,
                thresholds: Sequence[float] = (0.25, 0.5), min_iou: float = 0.3) -> Score:
    """検出器 1 つの見逃しと誤検出を数える (score_videos の 1 つ版)。"""
    return score_videos(video, frames, refs, {"": detector}, cfg, thresholds, min_iou)[""]


def model_input_size(session: Any, default: int = 640) -> int:
    """ONNX の入力の大きさ (正方形の一辺)。決まっていない (動的な) ときは default。

    export_onnx.py --imgsz 320 で書き出したモデルは、320x320 しか受け付けない。
    """
    shape = session.get_inputs()[0].shape
    side = shape[2] if len(shape) == 4 else None
    return side if isinstance(side, int) and side > 0 else default


# ---------------------------------------------------------------- コマンド


def cmd_candidates(args: argparse.Namespace) -> None:
    frames = [f for _, f in sample_frames(args.video, args.every_ms, args.max_frames)]
    median = median_image(frames)
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    stem = args.video.stem
    cv2.imwrite(str(out / f"{stem}_median.png"), median)
    small = cv2.resize(median, (1920, int(1920 * median.shape[0] / median.shape[1])))
    cv2.imwrite(str(out / f"{stem}_median_small.jpg"), small, [cv2.IMWRITE_JPEG_QUALITY, 90])
    crops = []
    for k, (box, dark) in enumerate(find_candidates(median)):
        x1, y1, x2, y2 = box
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        half = max(120, max(x2 - x1, y2 - y1) // 2 + 40)
        ox, oy = max(0, cx - half), max(0, cy - half)
        crop = median[oy:cy + half, ox:cx + half].copy()
        cv2.rectangle(crop, (x1 - ox, y1 - oy), (x2 - ox, y2 - oy), (0, 0, 255), 2)
        crop = cv2.resize(crop, (240, 240))
        cv2.putText(crop, str(k), (6, 30), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 255), 2)
        crops.append(crop)
        print(f"#{k:2d} box=[{x1}, {y1}, {x2}, {y2}]  大きさ {x2 - x1}x{y2 - y1}  暗さ {dark:.0f}")
    while crops and len(crops) % 6:
        crops.append(np.zeros((240, 240, 3), np.uint8))
    if crops:
        rows = [np.hstack(crops[i:i + 6]) for i in range(0, len(crops), 6)]
        cv2.imwrite(str(out / f"{stem}_candidates.jpg"), np.vstack(rows))
    print(f"{len(frames)} コマの中央値と候補の一覧を書き出しました: {out}")


def cmd_check(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    args.out.mkdir(parents=True, exist_ok=True)
    for video in cfg.videos:
        refs = reference_patches(iter_frames(video.path, video.every_ms), video.objects, cfg.pad)
        diffs: dict[str, list[float]] = {o.name: [] for o in video.objects}
        # 一覧画像は、長い動画でも大きくなりすぎないよう、最大 args.max_crops 枚に均等に間引く
        crops: dict[str, list[np.ndarray]] = {o.name: [] for o in video.objects}
        stride = dict.fromkeys(crops, 1)
        for k, (t, frame) in enumerate(iter_frames(video.path, video.every_ms)):
            for obj in video.objects:
                d = frame_diffs(t, frame, [obj], refs, cfg.pad)[obj.name]
                diffs[obj.name].append(d)
                x1, y1, x2, y2 = obj.box
                crop = cv2.resize(frame[max(0, y1 - 60):y2 + 60, max(0, x1 - 60):x2 + 60],
                                  (160, 160))
                color = (0, 200, 0) if d <= cfg.visible_diff else (0, 0, 255)
                cv2.rectangle(crop, (0, 0), (159, 159), color, 4)
                cv2.putText(crop, f"{t:.0f}s {d:.0f}", (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                            color, 2)
                crops[obj.name], stride[obj.name] = _keep_evenly(
                    crops[obj.name], k, stride[obj.name], crop, args.max_crops)
        for obj in video.objects:
            ds = diffs[obj.name]
            seen = sum(d <= cfg.visible_diff for d in ds)
            print(f"{video.name} {obj.name}: 見えている {seen}/{len(ds)} コマ "
                  f"(差 最小 {min(ds):.1f} / 中央 {float(np.median(ds)):.1f} / 最大 {max(ds):.1f})")
            tiles = crops[obj.name]
            while len(tiles) % 12:
                tiles.append(np.zeros((160, 160, 3), np.uint8))
            sheet = np.vstack([np.hstack(tiles[i:i + 12]) for i in range(0, len(tiles), 12)])
            cv2.imwrite(str(args.out / f"check_{video.name}_{obj.name}.jpg"), sheet)
    print(f"緑 = 見えている (使う)、赤 = 隠れている・まだない (使わない)。一覧画像: {args.out}")


def cmd_build(args: argparse.Namespace) -> None:
    counts = build_dataset(load_config(args.config), args.out)
    for name, c in counts.items():
        print(f"{name}: フンあり {c['pos']} / フンなし {c['neg']} / 使わない {c['skip']} タイル")
    print(f"書き出しました: {args.out}")


def cmd_evaluate(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    layouts = [tuple(int(x) for x in s.split("x")) for s in args.layouts]
    models = dict(m.split("=", 1) for m in args.models)
    ths = (0.25, 0.5)
    detectors: dict[str, Any] = {}
    for mname, mpath in models.items():
        base = Detector.from_model_path(
            Path(mpath), confidence_threshold=min(ths), iou_threshold=0.45,
            target_classes=[cfg.names[cfg.class_id]])
        base.input_size = model_input_size(base.session)  # 320 で書き出したモデルなど
        for cols, rows in layouts:
            detectors[f"{mname}\t{cols}x{rows}"] = (
                base if (cols, rows) == (1, 1)
                else TiledDetector(base, cols=cols, rows=rows, overlap=cfg.overlap))
    for video in cfg.videos:
        every_ms = args.every_ms or video.every_ms
        refs = reference_patches(iter_frames(video.path, every_ms), video.objects, cfg.pad)
        scores = score_videos(video, iter_frames(video.path, every_ms), refs, detectors, cfg, ths)
        n = next(iter(scores.values())).frames if scores else 0
        print(f"\n### {video.name} ({video.split}) {n} コマ")
        print(f"  {'モデル':<10} {'切り出し':<8} " + " ".join(
            f"{'見つけた≥' + str(t):>14} {'誤検出≥' + str(t):>10}" for t in ths))
        for key, s in scores.items():
            mname, layout = key.split("\t")
            cells = " ".join(
                f"{s.hits[t]:>8}/{s.visible:<5} {s.false_alarms[t]:>10}" for t in ths)
            print(f"  {mname:<10} {layout:<8} {cells}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="固定カメラの動画から、タイル単位の学習データを作る・評価する")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("candidates", help="フンの候補を探す (中央値の画像と、候補の一覧)")
    c.add_argument("video", type=Path)
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--every-ms", type=float, default=2000)
    c.add_argument("--max-frames", type=int, default=40,
                   help="中央値に使うコマの上限 (動画全体から均等に選ぶ)。4K は 1 コマ約 25MB")
    c.set_defaults(func=cmd_candidates)

    k = sub.add_parser("check", help="フンが見えているかの判定を、画像で確かめる")
    k.add_argument("config", type=Path)
    k.add_argument("--out", type=Path, required=True)
    k.add_argument("--max-crops", type=int, default=240,
                   help="一覧画像に並べるコマの上限 (動画全体から均等に選ぶ)")
    k.set_defaults(func=cmd_check)

    b = sub.add_parser("build", help="タイルの画像とラベルを書き出す")
    b.add_argument("config", type=Path)
    b.add_argument("--out", type=Path, required=True, help="空の (まだない) ディレクトリ")
    b.set_defaults(func=cmd_build)

    e = sub.add_parser("evaluate", help="動画ごとに、モデルの見逃しと誤検出を数える")
    e.add_argument("config", type=Path)
    e.add_argument("--models", nargs="+", required=True, metavar="名前=ONNX")
    e.add_argument("--layouts", nargs="+", default=["1x1", "3x2", "4x3"], metavar="列x行")
    e.add_argument("--every-ms", type=float, default=None, help="省略すると設定ファイルの値")
    e.set_defaults(func=cmd_evaluate)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
