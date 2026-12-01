"""training/video_tiles.py のテスト。

小さな合成動画 (暗い四角 = フン、明るい四角 = 犬) で確かめる。
"""

import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "training"))
import video_tiles as vt  # noqa: E402

from poopcam.detector import Detection  # noqa: E402

W, H, FPS = 640, 360, 10
POOP = (300, 120, 340, 150)        # 動画の中のフン (左, 上, 右, 下)
DOG = (250, 100, 400, 200)         # フンに重なる犬
OCCLUDED = range(15, 25)           # 1.5〜2.4 秒は、犬がフンを隠す


def make_video(path: Path, n_frames: int = 40, occluded=OCCLUDED) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
    if not writer.isOpened():
        pytest.skip("この環境では mp4 を書き出せません")
    rng = np.random.default_rng(0)
    background = (200 + rng.integers(-4, 5, (H, W, 3))).astype(np.uint8)
    for i in range(n_frames):
        frame = background.copy()
        frame[POOP[1]:POOP[3], POOP[0]:POOP[2]] = 20
        if i in occluded:
            frame[DOG[1]:DOG[3], DOG[0]:DOG[2]] = 235
        writer.write(frame)
    writer.release()
    return path


def config_dict(video: Path, **overrides) -> dict:
    cfg = {
        "layouts": [[2, 2]], "overlap": 0.2,
        "videos": {"v1": {"path": str(video), "split": "val", "every_ms": 500,
                          "objects": [{"name": "A", "box": list(POOP)}]}},
    }
    cfg.update(overrides)
    return cfg


# ---------------------------------------------------------------- 設定


def test_parse_config_resolves_relative_paths_and_applies_defaults(tmp_path):
    cfg = vt.parse_config({"videos": {"a": {"path": "videos/a.mp4", "split": "train",
                                            "objects": [{"name": "X", "box": [1, 2, 30, 40]}]}}},
                          tmp_path)
    video = cfg.videos[0]
    assert video.path == tmp_path / "videos/a.mp4"
    assert video.objects[0].box == (1, 2, 30, 40) and video.every_ms == 1000
    assert cfg.layouts == ((3, 2), (4, 3)) and cfg.class_id == 1


@pytest.mark.parametrize("change,message", [
    ({"split": "dev"}, "split"),
    ({"objects": [{"name": "X", "box": [5, 5, 5, 9]}]}, "枠"),
    ({"objects": [{"name": "X", "box": [1, 2, 3]}]}, "枠"),
    ({"objects": [{"name": "X", "box": [1, 2, 9, 9]}, {"name": "X", "box": [2, 3, 9, 9]}]},
     "重複"),
])
def test_parse_config_rejects_bad_videos(tmp_path, change, message):
    video = {"path": "a.mp4", "split": "train", "objects": []} | change
    with pytest.raises(ValueError, match=message):
        vt.parse_config({"videos": {"a": video}}, tmp_path)


@pytest.mark.parametrize("data,message", [
    ({}, "videos"),
    ({"videos": {"a/b": {"path": "x", "split": "train"}}}, "英数字"),
    ({"videos": {"a": {"path": "x", "split": "train"}}, "class_id": 5}, "class_id"),
    ({"videos": {"a": {"path": "x", "split": "train"}}, "layouts": [[0, 2]]}, "layouts"),
    ({"videos": {"a": {"path": "x", "split": "train"}}, "overlap": 1.0}, "overlap"),
])
def test_parse_config_rejects_bad_settings(tmp_path, data, message):
    with pytest.raises(ValueError, match=message):
        vt.parse_config(data, tmp_path)


def test_the_example_config_is_valid():
    path = Path(__file__).resolve().parents[1] / "training" / "video_tiles.example.yaml"
    cfg = vt.load_config(path)
    assert [v.split for v in cfg.videos] == ["train", "test"]
    assert cfg.videos[0].ignore and len(cfg.videos[0].objects) == 2


# ---------------------------------------------------------------- 幾何


def test_overlap_ratio_and_iou():
    assert vt.overlap_ratio((10, 10, 20, 20), (0, 0, 100, 100)) == 1.0
    assert vt.overlap_ratio((10, 10, 20, 20), (15, 0, 100, 100)) == 0.5
    assert vt.overlap_ratio((10, 10, 20, 20), (50, 50, 60, 60)) == 0.0
    assert vt.iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0
    assert vt.iou((0, 0, 10, 10), (5, 0, 15, 10)) == pytest.approx(1 / 3)
    assert vt.iou((0, 0, 10, 10), (20, 20, 30, 30)) == 0.0


def make_video_cfg(**kw):
    obj = vt.Obj("A", (300, 120, 340, 150))
    video = vt.Video("v", Path("x.mp4"), "train", 1000, (obj,), kw.get("ignore", ()))
    return video, vt.Config((video,), inside=0.6, class_id=1)


def test_window_labels_are_normalised_to_the_tile():
    video, cfg = make_video_cfg()
    labels = vt.window_labels(video, {"A": True}, (200, 100, 400, 200), cfg)
    # タイルは 200x100。フンは (100..140, 20..50) → 中心 (120, 35)、大きさ 40x30
    assert labels == ["1 0.600000 0.350000 0.200000 0.300000"]


def test_window_labels_skip_what_cannot_be_trusted():
    video, cfg = make_video_cfg(ignore=((10, 10, 30, 30),))
    visible, hidden = {"A": True}, {"A": False}
    assert vt.window_labels(video, visible, (0, 0, 100, 100), cfg) is None      # ignore を含む
    assert vt.window_labels(video, visible, (320, 100, 500, 200), cfg) is None  # 半分しか入らない
    assert vt.window_labels(video, hidden, (200, 100, 400, 200), cfg) is None   # 隠れている
    # フンに触れないタイルは、フンなし (空のラベル) として使える
    assert vt.window_labels(video, visible, (400, 200, 600, 300), cfg) == []


# ---------------------------------------------------------------- 動画


def test_visibility_flags_the_frames_where_the_dog_covers_the_poop(tmp_path):
    frames = vt.sample_frames(make_video(tmp_path / "v.mp4"), 500)
    assert len(frames) == 8                                  # 4 秒を 0.5 秒おき
    diffs = vt.visibility(frames, vt.Obj("A", POOP), pad=12)
    visible = [d <= 10 for d in diffs]
    assert visible == [True, True, True, False, False, True, True, True]  # 1.5 秒と 2.0 秒が隠れる


def test_frames_before_ref_from_are_never_visible(tmp_path):
    # 犬のいない動画で、2 秒より前を「まだない」扱いにすると、
    # 画像の差に関係なく、見えていない判定になる
    frames = vt.sample_frames(make_video(tmp_path / "v.mp4", occluded=()), 500)
    diffs = vt.visibility(frames, vt.Obj("A", POOP, ref_from=2.0), pad=12)
    assert [d <= 10 for d in diffs] == [False] * 4 + [True] * 4
    with pytest.raises(ValueError, match="ref_from"):
        vt.visibility(frames, vt.Obj("A", POOP, ref_from=99), pad=12)


def test_a_faint_object_is_not_labelled_before_it_appears():
    # 濃淡差の小さな小さいフンは、現れる前も参照との差が小さく (約 4)、見えていると判定されていた
    # (Codex の指摘)。ref_from より前は、画像の差に頼らずに「まだない」とする
    frames = []
    for i in range(8):
        f = np.full((120, 160, 3), 200, np.uint8)
        if i >= 4:                                       # 2 秒目から現れる
            f[50:60, 70:80] = 150                        # 10x10、濃淡差 50
        frames.append((i * 0.5, f))
    diffs = vt.visibility(frames, vt.Obj("A", (70, 50, 80, 60), ref_from=2.0), pad=12)
    assert [d <= 10 for d in diffs] == [False] * 4 + [True] * 4


def test_sample_frames_keeps_at_most_max_frames_spread_over_the_whole_video(tmp_path):
    # 中央値の画像のために、4K のコマ (約 25MB) を溜めすぎない。最初だけでなく全体から選ぶ
    video = make_video(tmp_path / "v.mp4")              # 4 秒
    frames = vt.sample_frames(video, 100, max_frames=5)
    assert 3 <= len(frames) <= 5
    assert frames[0][0] == 0.0 and frames[-1][0] >= 2.4
    times = [t for t, _ in frames]
    gaps = {round(b - a, 1) for a, b in zip(times, times[1:], strict=False)}
    assert len(gaps) == 1                                # 均等な間隔


def test_iter_frames_does_not_keep_frames(tmp_path):
    frames = vt.iter_frames(make_video(tmp_path / "v.mp4"), 500)
    assert not isinstance(frames, list)
    assert sum(1 for _ in frames) == 8


def test_reference_keeps_only_a_bounded_number_of_patches(tmp_path):
    video = make_video(tmp_path / "v.mp4", occluded=())
    refs = vt.reference_patches(vt.iter_frames(video, 100), [vt.Obj("A", POOP)], pad=12,
                                max_refs=4)
    assert refs["A"].shape == (POOP[3] - POOP[1] + 24, POOP[2] - POOP[0] + 24)
    assert refs["A"][12 + 15, 12 + 20] < 60              # 中心は暗いフン
    assert refs["A"][0, 0] > 180                         # まわりの余白は明るい床


def test_a_video_without_poop_is_read_only_once(tmp_path, monkeypatch):
    # フンのない (誤検出を数える) 長い動画は、参照を作るために読み直さない
    video = make_video(tmp_path / "v.mp4")
    data = config_dict(video)
    data["videos"]["v1"]["objects"] = []
    yielded = []
    real = vt.iter_frames

    def counting(*args):
        for item in real(*args):
            yielded.append(item[0])
            yield item

    monkeypatch.setattr(vt, "iter_frames", counting)
    counts = vt.build_dataset(vt.parse_config(data, tmp_path), tmp_path / "out")["v1"]
    assert counts["pos"] == 0 and counts["neg"] == 32
    assert len(yielded) == 8                             # 8 コマを 1 回だけ読んだ


def test_sample_frames_errors(tmp_path):
    with pytest.raises(FileNotFoundError):
        vt.sample_frames(tmp_path / "none.mp4", 500)


def test_build_dataset_writes_labelled_tiles_and_skips_the_hidden_ones(tmp_path):
    video = make_video(tmp_path / "v.mp4")
    cfg = vt.parse_config(config_dict(video), tmp_path)
    out = tmp_path / "out"
    counts = vt.build_dataset(cfg, out)["v1"]
    # 2x2 のタイル。フンは上の 2 枚に全体が入る。見えている 6 コマ x 2 = 12 枚がフンあり。
    # 隠れている 2 コマの上の 2 枚 (4 枚) は使わない。
    # 下の 2 枚は、全 8 コマでフンなし (16 枚。val は全部残す)
    assert counts == {"pos": 12, "neg": 16, "skip": 4}
    images = sorted((out / "val" / "images").glob("*.jpg"))
    labels = sorted((out / "val" / "labels").glob("*.txt"))
    assert len(images) == len(labels) == 28
    with_labels = [p for p in labels if p.read_text().strip()]
    assert len(with_labels) == 12
    first = with_labels[0].read_text().split()
    assert first[0] == "1" and all(0 < float(v) < 1 for v in first[1:])
    # タイルの画像の大きさは、tile_windows と同じ
    img = cv2.imread(str(images[0]))
    assert img.shape[1] < W and img.shape[0] < H
    data = yaml.safe_load((out / "data.yaml").read_text())
    assert set(data) == {"val", "names"} and data["names"] == {0: "Home", 1: "Poop"}


def test_build_dataset_keeps_only_some_negatives_for_train_and_is_repeatable(tmp_path):
    video = make_video(tmp_path / "v.mp4")
    data = config_dict(video, negative_keep=0.5)
    data["videos"]["v1"]["split"] = "train"
    cfg = vt.parse_config(data, tmp_path)
    a = vt.build_dataset(cfg, tmp_path / "a")["v1"]
    b = vt.build_dataset(cfg, tmp_path / "b")["v1"]
    assert a == b and a["pos"] == 12 and 0 < a["neg"] < 16   # 乱数は固定なので、同じ結果になる
    assert sorted(p.name for p in (tmp_path / "a/train/images").glob("*")) == \
        sorted(p.name for p in (tmp_path / "b/train/images").glob("*"))


def test_build_dataset_refuses_to_mix_into_an_existing_output(tmp_path):
    video = make_video(tmp_path / "v.mp4")
    cfg = vt.parse_config(config_dict(video), tmp_path)
    (tmp_path / "out" / "val").mkdir(parents=True)
    with pytest.raises(FileExistsError):
        vt.build_dataset(cfg, tmp_path / "out")


def test_test_split_is_not_in_data_yaml(tmp_path):
    video = make_video(tmp_path / "v.mp4")
    data = config_dict(video)
    data["videos"]["v1"]["split"] = "test"
    out = tmp_path / "out"
    vt.build_dataset(vt.parse_config(data, tmp_path), out)
    assert (out / "test" / "images").is_dir()
    assert set(yaml.safe_load((out / "data.yaml").read_text())) == {"names"}


# ---------------------------------------------------------------- 評価


class StubDetector:
    """フンの枠をそのまま返し、フンのない場所の誤検出 1 件と、ignore の場所の 1 件も返す。"""

    def __init__(self, hit_confidence=0.9, ignore_box=None):
        self.hit_confidence, self.ignore_box = hit_confidence, ignore_box

    def detect(self, frame):
        out = [Detection("Poop", self.hit_confidence, POOP),
               Detection("Poop", 0.6, (10, 10, 40, 40))]       # フンのない場所
        if self.ignore_box:
            out.append(Detection("Poop", 0.9, self.ignore_box))
        return out


def references(video: vt.Video, cfg: vt.Config) -> dict:
    return vt.reference_patches(vt.iter_frames(video.path, 500), video.objects, cfg.pad)


def test_score_video_counts_hits_and_false_alarms(tmp_path):
    video_path = make_video(tmp_path / "v.mp4")
    cfg = vt.parse_config(config_dict(video_path), tmp_path)
    video = cfg.videos[0]
    score = vt.score_video(video, vt.iter_frames(video.path, 500), references(video, cfg),
                           StubDetector(0.9), cfg, (0.25, 0.5, 0.95))
    assert score.frames == 8 and score.visible == 6
    # 見えているコマだけが数に入る。確信度 0.95 には届かない
    assert score.hits == {0.25: 6, 0.5: 6, 0.95: 0}
    assert score.false_alarms[0.25] == 8 and score.false_alarms[0.5] == 8   # 毎コマ 1 件


def test_score_video_does_not_count_detections_in_ignore_zones(tmp_path):
    video_path = make_video(tmp_path / "v.mp4")
    data = config_dict(video_path)
    data["videos"]["v1"]["ignore"] = [[500, 250, 560, 300]]
    cfg = vt.parse_config(data, tmp_path)
    video = cfg.videos[0]
    score = vt.score_video(video, vt.iter_frames(video.path, 500), references(video, cfg),
                           StubDetector(ignore_box=(505, 255, 555, 295)), cfg, (0.5,))
    assert score.false_alarms[0.5] == 8                  # ignore の場所の検出は、数に入らない


def test_score_videos_scores_several_detectors_in_one_pass(tmp_path):
    video_path = make_video(tmp_path / "v.mp4")
    cfg = vt.parse_config(config_dict(video_path), tmp_path)
    video = cfg.videos[0]
    scores = vt.score_videos(video, vt.iter_frames(video.path, 500), references(video, cfg),
                             {"strong": StubDetector(0.9), "weak": StubDetector(0.3)}, cfg, (0.5,))
    assert scores["strong"].hits[0.5] == 6 and scores["weak"].hits[0.5] == 0


class FakeSession:
    def __init__(self, shape):
        self.shape = shape

    def get_inputs(self):
        from types import SimpleNamespace
        return [SimpleNamespace(shape=self.shape)]


@pytest.mark.parametrize("shape,expected", [
    ([1, 3, 320, 320], 320),                             # --imgsz 320 で書き出したモデル
    ([1, 3, 640, 640], 640),
    (["batch", 3, "height", "width"], 640),              # 動的なモデルは、既定の大きさ
])
def test_model_input_size(shape, expected):
    assert vt.model_input_size(FakeSession(shape)) == expected


# ---------------------------------------------------------------- 候補の探索・コマンド


def test_find_candidates_finds_a_dark_blob_on_a_light_background():
    img = np.full((540, 960, 3), 200, np.uint8)
    img[200:230, 400:440] = 25                           # 4K の 1/4 の画像。暗い塊は 40x30
    found = vt.find_candidates(img)
    assert found and found[0][0] == (400, 200, 440, 230)


def test_median_image_removes_what_moves():
    frames = [np.full((20, 30, 3), 100, np.uint8) for _ in range(5)]
    frames[1][:, :10] = 250                              # 1 コマだけ、何かが通る
    assert (vt.median_image(frames) == 100).all()


def test_commands_run_end_to_end(tmp_path, capsys):
    video = make_video(tmp_path / "v.mp4")
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(config_dict(video)), encoding="utf-8")

    vt.main(["candidates", str(video), "--out", str(tmp_path / "cand"), "--every-ms", "500"])
    assert (tmp_path / "cand" / "v_median.png").exists()
    assert "box=[" in capsys.readouterr().out

    vt.main(["check", str(config), "--out", str(tmp_path / "check")])
    assert (tmp_path / "check" / "check_v1_A.jpg").exists()
    assert "見えている 6/8" in capsys.readouterr().out

    vt.main(["build", str(config), "--out", str(tmp_path / "built")])
    assert "フンあり 12" in capsys.readouterr().out
