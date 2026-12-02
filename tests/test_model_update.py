"""model_update.py (サーバー版が、一覧ファイルの最新のモデルに、再起動せずに切り替える) のテスト。

通信は偽のセッション (tests/fake_http.py) で行い、実際の GitHub には取りに行かない。
検出器は、ファイルの中身 (<印>|<クラス名,...>) からクラス名を読む偽のものにする (ONNX は使わない)。
本物の読み込み (onnxruntime) は、同梱の poop.onnx で確かめる。
"""

import gc
import hashlib
import json
import threading
import time
import weakref
from pathlib import Path

import numpy as np
import pytest
import requests
from fastapi.testclient import TestClient

from poopcam.config import Settings
from poopcam.detector import TiledDetector
from poopcam.main import run
from poopcam.model_manifest import DEFAULT_MANIFEST_URL, RELEASES_URL_PREFIX
from poopcam.model_update import STATE_FILE, ModelUpdater
from poopcam.pipeline import DetectionPipeline
from poopcam.server import create_app, create_app_from_settings
from poopcam.storage import ImageStorage
from tests.fake_http import FakeResponse, FakeSession

ROOT = Path(__file__).resolve().parents[1]
POOP_ONNX = ROOT / "src" / "poopcam" / "models" / "poop.onnx"


def model_bytes(tag: str, names=("Home", "Poop"), input_size: int = 640) -> bytes:
    return f"{tag}|{','.join(names)}|{input_size}".encode()


def sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


class FakeDetector:
    """ファイルの中身 (<印>|<クラス名,...>|<入力の大きさ>) からクラス名を読む。

    Detector と同じく、モデルにないクラスを指定すると ValueError。入力の大きさが固定のモデルと
    同じく、INPUT_SIZE がモデルの入力と違うと、作るときではなく推論のときに失敗する。
    """

    def __init__(self, path, target_classes, input_size=640, seen=None):
        tag, names, model_input = Path(path).read_bytes().decode().split("|")
        self.tag = tag
        self.class_names = names.split(",")
        self.target_classes = set(target_classes)
        self.input_size = input_size
        self.model_input = int(model_input)
        self.seen = seen
        missing = self.target_classes - set(self.class_names)
        if missing:
            raise ValueError(f"モデルに存在しないクラスが指定されています: {sorted(missing)}")

    def detect(self, frame):
        if self.input_size != self.model_input:
            raise ValueError(f"Got invalid dimensions for input: {self.input_size}")
        if self.seen is not None:
            self.seen.append((self.tag, frame.shape[:2]))
        return []


def fake_build(settings, path):
    return FakeDetector(path, settings.target_classes, settings.input_size)


def manifest(body: bytes, name="poop-test", version=2, **changes) -> dict:
    data = {
        "schema": 1, "name": name, "version": version, "label": f"試験用 v{version}",
        "url": f"{RELEASES_URL_PREFIX}{name}-v{version}/{name}.onnx",
        "sha256": sha256(body), "size": len(body),
        "names": ["Home", "Poop"], "target_classes": ["Poop"],
        "recommended": {"tiles": "4x2"},
    }
    data.update(changes)
    return data


def json_response(data) -> FakeResponse:
    return FakeResponse(json.dumps(data).encode())


@pytest.fixture
def settings(tmp_path) -> Settings:
    local = tmp_path / "local.onnx"  # MODEL_PATH (手元のモデル)
    local.write_bytes(model_bytes("local"))
    return Settings(_env_file=None, model_update="auto", model_path=local,
                    target_classes=["Poop"], model_update_dir=tmp_path / "models")


def make_updater(settings, *responses, build=fake_build):
    session = FakeSession(*responses)
    return ModelUpdater(settings, build=build, session=session), session


def make_pipeline(detector, tmp_path) -> DetectionPipeline:
    return DetectionPipeline(detector, [], ImageStorage(tmp_path / "cap"), cooldown_sec=600)


def files_in(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir()) if directory.exists() else []


# --- Issue #39 のテストの例 ---


def test_success_switches_the_pipeline_detector(settings, tmp_path, caplog):
    body = model_bytes("v2")
    data = manifest(body)
    updater, session = make_updater(settings, json_response(data), FakeResponse(body))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)
    assert pipeline.detector.tag == "local"
    assert updater.current.source == "local"

    caplog.set_level("INFO")
    prepared = updater.prepare()
    assert prepared is not None
    assert pipeline.detector.tag == "local"  # 準備しただけでは、まだ差し替えない
    updater.activate(prepared, pipeline)

    assert pipeline.detector.tag == "v2"
    assert updater.current.public() == {"source": "release", "name": "poop-test", "version": 2,
                                        "label": "試験用 v2"}
    assert [c["url"] for c in session.calls] == [DEFAULT_MANIFEST_URL, data["url"]]
    models = settings.model_update_dir
    assert (models / "poop-test-v2.onnx").read_bytes() == body
    assert files_in(models) == ["model-update.json", "poop-test-v2.onnx"]  # .part が残らない
    # どの版からどの版に切り替えたかと、勧めるタイルの分け方をログに出す
    assert "手元のモデル (local.onnx) → poop-test v2" in caplog.text
    assert "4x2" in caplog.text


def test_same_version_is_not_downloaded_again(settings, tmp_path):
    body = model_bytes("v2")
    data = manifest(body)
    updater, session = make_updater(settings, json_response(data), FakeResponse(body),
                                    json_response(data))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)
    updater.activate(updater.prepare(), pipeline)
    switched = pipeline.detector

    assert updater.prepare() is None  # 版が同じ → 取得しない
    assert len(session.calls) == 3  # 一覧ファイル・モデル・一覧ファイル
    assert pipeline.detector is switched


def test_model_path_with_the_same_hash_is_not_downloaded(settings, tmp_path):
    # README の手順で、一覧ファイルと同じモデルを MODEL_PATH に置いていたとき
    data = manifest(settings.model_path.read_bytes())
    updater, session = make_updater(settings, json_response(data))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)
    assert updater.prepare() is None
    assert len(session.calls) == 1
    assert pipeline.detector.tag == "local"
    # 一覧ファイルの版だと分かったので、名前と版を出す
    assert updater.current.public()["name"] == "poop-test"


def test_hash_mismatch_does_not_switch_and_leaves_no_part_file(settings, tmp_path):
    body = model_bytes("v2")
    broken = model_bytes("v3")  # 大きさは同じで、ハッシュだけが違う
    assert len(broken) == len(body)
    # 取得は数回やり直すので、毎回違う中身を返す
    updater, session = make_updater(settings, json_response(manifest(body)),
                                    *[FakeResponse(broken) for _ in range(4)])
    pipeline = make_pipeline(updater.load_initial(), tmp_path)

    assert updater.prepare() is None
    assert pipeline.detector.tag == "local"
    assert updater.current.source == "local"
    assert files_in(settings.model_update_dir) == []  # .part も、途中のファイルも残らない
    # 中身が違うと分かった版は、次に確かめたときに取得し直さない (間隔を短くしても取り続けない)
    session.responses.append(json_response(manifest(body)))
    assert updater.prepare() is None
    assert len(session.calls) == 6  # 一覧ファイル・取得 4 回・一覧ファイル


def test_network_error_while_downloading_is_retried_next_time(settings, tmp_path):
    body = model_bytes("v2")
    data = manifest(body)
    updater, session = make_updater(
        settings, json_response(data), *[requests.ConnectionError("切れました")] * 4,
        json_response(data), FakeResponse(body))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)
    assert updater.prepare() is None  # 通信が切れた → 今のモデルのまま
    assert pipeline.detector.tag == "local"
    updater.activate(updater.prepare(), pipeline)  # 次に確かめたときに取り直す
    assert pipeline.detector.tag == "v2"


def test_missing_target_classes_do_not_switch(settings, tmp_path, caplog):
    body = model_bytes("dog", names=("dog",))
    data = manifest(body, names=["dog"], target_classes=["dog"])
    updater, session = make_updater(settings, json_response(data))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)

    assert updater.prepare() is None
    assert pipeline.detector.tag == "local"
    assert len(session.calls) == 1  # クラスが足りないので、モデルを取得しない
    assert "TARGET_CLASSES のクラス ['Poop'] がない" in caplog.text


def test_class_names_different_from_the_manifest_do_not_switch(settings, tmp_path):
    # 一覧ファイルの names と、ONNX のクラス名 (番号の順) が違う → 別のクラスを知らせかねない
    body = model_bytes("v2", names=("Poop", "Home"))
    data = manifest(body)
    updater, session = make_updater(settings, json_response(data), FakeResponse(body),
                                    json_response(data))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)

    assert updater.prepare() is None
    assert pipeline.detector.tag == "local"
    assert files_in(settings.model_update_dir) == []  # 使えないファイルは残さない
    # 次に確かめたときも、同じ版は取得し直さない
    assert updater.prepare() is None
    assert len(session.calls) == 3


def test_model_with_a_different_input_size_does_not_switch(settings, tmp_path):
    # INPUT_SIZE=320 と、320 で書き出したモデルで監視しているところに、入力が 640 固定の版が来た
    # (Codex の指摘)。差し替える前に 1 回推論して確かめ、今のモデルで続ける
    settings.model_path.write_bytes(model_bytes("local", input_size=320))
    s320 = settings.model_copy(update={"input_size": 320})
    body = model_bytes("v2", input_size=640)
    data = manifest(body)
    updater, session = make_updater(s320, json_response(data), FakeResponse(body),
                                    json_response(data))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)

    assert updater.prepare() is None
    assert pipeline.detector.tag == "local"
    pipeline.process(np.zeros((8, 8, 3), dtype=np.uint8))  # 検出は続けられる
    assert files_in(settings.model_update_dir) == []
    assert updater.prepare() is None  # 同じ版は取得し直さない
    assert len(session.calls) == 3


def test_restart_skips_a_saved_model_that_does_not_fit_input_size(settings, tmp_path):
    body = model_bytes("v2", input_size=640)
    first, _ = make_updater(settings, json_response(manifest(body)), FakeResponse(body))
    first.load_initial()
    first.activate(first.prepare())

    # .env の INPUT_SIZE を 320 に変えて再起動した
    settings.model_path.write_bytes(model_bytes("local", input_size=320))
    again, _ = make_updater(settings.model_copy(update={"input_size": 320}))
    assert again.load_initial().tag == "local"


def test_network_error_keeps_the_current_model(settings, tmp_path, caplog):
    updater, _ = make_updater(settings, requests.ConnectionError("つながりません"))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)

    assert updater.prepare() is None
    assert pipeline.detector.tag == "local"
    assert "今のモデル (手元のモデル (local.onnx)) で検出を続けます" in caplog.text
    pipeline.process(np.zeros((8, 8, 3), dtype=np.uint8))  # 検出は続けられる


@pytest.mark.parametrize("bad", [
    {"url": "https://example.com/poop-test.onnx"},       # このリポジトリの Releases 以外
    {"schema": 2},                                        # 知らない書式の版
    {"sha256": "x"},                                      # 書式が正しくない
])
def test_unusable_manifest_keeps_the_current_model(settings, tmp_path, bad):
    updater, session = make_updater(settings, json_response(manifest(model_bytes("v2"), **bad)))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)
    assert updater.prepare() is None
    assert len(session.calls) == 1
    assert pipeline.detector.tag == "local"


def test_manifest_that_is_not_json_or_too_large_is_ignored(settings, tmp_path):
    updater, _ = make_updater(settings, FakeResponse(b"<html>"),
                              FakeResponse(b" " * (64 * 1024 + 1)))
    updater.load_initial()
    assert updater.prepare() is None
    assert updater.prepare() is None


# --- 古いファイルの片付け ---


def test_keeps_only_the_current_and_previous_downloaded_files(settings, tmp_path):
    models = settings.model_update_dir
    models.mkdir()
    (models / "poop.onnx").write_bytes(b"hand-placed")  # 手で置いたモデルは消さない
    bodies = {v: model_bytes(f"v{v}") for v in (1, 2, 3)}
    responses = []
    for v in (1, 2, 3):
        responses += [json_response(manifest(bodies[v], version=v)), FakeResponse(bodies[v])]
    updater, _ = make_updater(settings, *responses)
    pipeline = make_pipeline(updater.load_initial(), tmp_path)

    for _ in range(3):
        updater.activate(updater.prepare(), pipeline)

    assert pipeline.detector.tag == "v3"
    assert files_in(models) == ["model-update.json", "poop-test-v2.onnx", "poop-test-v3.onnx",
                                "poop.onnx"]
    state = json.loads((models / STATE_FILE).read_text(encoding="utf-8"))
    assert (state["active"]["file"], state["previous"]["file"]) == (
        "poop-test-v3.onnx", "poop-test-v2.onnx")


def test_going_back_to_the_previous_version_reuses_its_file(settings, tmp_path):
    # 一覧ファイルを前の版に戻したとき (docs/publish-model.md)、残してあるファイルを使う
    b1, b2 = model_bytes("v1"), model_bytes("v2")
    updater, session = make_updater(
        settings, json_response(manifest(b1, version=1)), FakeResponse(b1),
        json_response(manifest(b2, version=2)), FakeResponse(b2),
        json_response(manifest(b1, version=1)))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)
    for _ in range(3):
        updater.activate(updater.prepare(), pipeline)
    assert pipeline.detector.tag == "v1"
    assert len(session.calls) == 5  # 3 回目は、一覧ファイルだけ


def test_a_broken_state_file_never_deletes_other_files(settings, tmp_path):
    models = settings.model_update_dir
    models.mkdir()
    (models / "poop.onnx").write_bytes(b"hand-placed")
    (models / STATE_FILE).write_text(json.dumps(
        {"active": {"file": "../local.onnx"}, "previous": {"file": "poop.onnx"}}))
    body = model_bytes("v2")
    updater, _ = make_updater(settings, json_response(manifest(body)), FakeResponse(body))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)
    assert pipeline.detector.tag == "local"
    updater.activate(updater.prepare(), pipeline)
    assert (models / "poop.onnx").exists()
    assert settings.model_path.exists()


# --- 起動時 ---


def test_restart_starts_with_the_downloaded_model_without_network(settings, tmp_path):
    body = model_bytes("v2")
    first, _ = make_updater(settings, json_response(manifest(body)), FakeResponse(body))
    first.load_initial()
    first.activate(first.prepare())

    # 再起動。ネットワークがなくても、前に取得したモデルで動き出す
    again, session = make_updater(settings, requests.ConnectionError("つながりません"))
    pipeline = make_pipeline(again.load_initial(), tmp_path)
    assert pipeline.detector.tag == "v2"
    assert again.current.public()["version"] == 2
    assert session.calls == []  # 一覧ファイルは、背景で確かめる (起動を待たせない)
    assert again.prepare() is None


def test_restart_falls_back_to_model_path_when_the_saved_file_is_broken(settings, tmp_path):
    body = model_bytes("v2")
    first, _ = make_updater(settings, json_response(manifest(body)), FakeResponse(body))
    first.load_initial()
    first.activate(first.prepare())
    (settings.model_update_dir / "poop-test-v2.onnx").write_bytes(model_bytes("tampered"))

    again, _ = make_updater(settings)
    assert again.load_initial().tag == "local"
    assert again.current.source == "local"


def test_restart_skips_a_saved_model_without_the_target_classes(settings, tmp_path):
    body = model_bytes("v2")
    first, _ = make_updater(settings, json_response(manifest(body)), FakeResponse(body))
    first.load_initial()
    first.activate(first.prepare())

    # .env を ["dog"] と dog のモデルに戻した
    settings.model_path.write_bytes(model_bytes("dog", names=("dog",)))
    dog = settings.model_copy(update={"target_classes": ["dog"]})
    again, _ = make_updater(dog)
    assert again.load_initial().tag == "dog"


def test_without_any_model_the_manifest_version_is_downloaded_at_startup(settings, tmp_path):
    settings.model_path.unlink()
    body = model_bytes("v2")
    updater, _ = make_updater(settings, json_response(manifest(body)), FakeResponse(body))
    assert updater.load_initial().tag == "v2"
    assert updater.current.public()["name"] == "poop-test"


def test_without_any_model_and_network_startup_fails_clearly(settings):
    settings.model_path.unlink()
    updater, _ = make_updater(settings, requests.ConnectionError("つながりません"))
    with pytest.raises(FileNotFoundError, match="モデルがありません"):
        updater.load_initial()


def test_off_uses_model_path_and_never_touches_the_network(settings, tmp_path):
    off = settings.model_copy(update={"model_update": "off"})
    updater, session = make_updater(off)
    assert updater.enabled is False
    assert updater.load_initial().tag == "local"
    assert session.calls == []


# --- ラズパイモード: 別のスレッドで準備し、メインループの切れ目で差し替える ---


class LoopCamera:
    """コマ (8x8) を返し続ける。新しいモデル (v2) で数コマ処理したか、上限まで読んだら止める。

    止めるときに、起動時の検出器 (initial) がまだ残っているかを調べる。
    """

    def __init__(self, stop, seen, initial, limit=2000):
        self.stop = stop
        self.seen = seen
        self.initial = initial
        self.reads = 0
        self.limit = limit
        self.initial_alive_after_swap = None

    def read(self):
        self.reads += 1
        if self.reads >= self.limit or loop_tags(self.seen).count("v2") >= 3:
            gc.collect()
            self.initial_alive_after_swap = self.initial() is not None
            self.stop.set()
        time.sleep(0.002)
        return np.zeros((8, 8, 3), dtype=np.uint8)

    def close(self):
        pass


def loop_tags(seen):
    """メインループのコマ (8x8) を処理した検出器の印 (差し替える前の試しの推論は除く)。"""
    return [tag for tag, shape in seen if shape == (8, 8)]


def test_raspberry_pi_loop_swaps_the_detector_between_frames(settings, tmp_path):
    seen: list = []

    def build(s, path):
        return FakeDetector(path, s.target_classes, s.input_size, seen)

    body = model_bytes("v2")
    updater, _ = make_updater(settings, json_response(manifest(body)), FakeResponse(body),
                              build=build)
    stop = threading.Event()
    initial = updater.load_initial()
    camera = LoopCamera(stop, seen, weakref.ref(initial))
    holder = [initial]
    del initial
    # main.cli と同じく、起動時の検出器をリストで渡し、呼ぶ側に残さない
    assert run(settings, camera, holder, [], ImageStorage(tmp_path / "cap"),
               stop, dry_run=True, paced=False, updater=updater)
    assert holder == []

    assert camera.reads < camera.limit, "上限まで回っても、差し替わりませんでした"
    assert updater.current.version == 2
    # はじめは手元のモデル、差し替えたあとは新しいモデルだけ (古いものに戻らない)
    tags = loop_tags(seen)
    switched = tags.index("v2")
    assert switched > 0 and set(tags[:switched]) == {"local"} and set(tags[switched:]) == {"v2"}
    # 差し替えたあとは、起動時の検出器 (古いセッション) を手放している (Codex の指摘)
    assert camera.initial_alive_after_swap is False


def test_background_thread_prepares_and_apply_pending_swaps(settings, tmp_path):
    body = model_bytes("v2")
    updater, _ = make_updater(settings, json_response(manifest(body)), FakeResponse(body))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)
    stop = threading.Event()
    thread = updater.start_background(stop)
    try:
        deadline = time.monotonic() + 5
        while not updater.apply_pending(pipeline):
            assert time.monotonic() < deadline, "準備が終わりません"
            time.sleep(0.01)
    finally:
        stop.set()
        thread.join(5)
    assert pipeline.detector.tag == "v2"
    assert not thread.is_alive()


# --- スマホモード: 起動時の処理 (lifespan) で背景のタスクを始める ---


def test_server_switches_in_the_background_and_health_shows_the_model(settings, tmp_path):
    body = model_bytes("v2")
    updater, _ = make_updater(settings, json_response(manifest(body)), FakeResponse(body))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)
    app = create_app(settings, pipeline, None, updater=updater)

    with TestClient(app) as client:
        deadline = time.monotonic() + 5
        while (health := client.get("/api/health").json())["model"]["name"] is None:
            assert time.monotonic() < deadline, "切り替わりません"
            time.sleep(0.02)

    assert health["model"] == {"source": "release", "name": "poop-test", "version": 2,
                               "label": "試験用 v2"}
    assert health["target_classes"] == ["Poop"]
    assert pipeline.detector.tag == "v2"
    # トークンなしで見えるので、ファイルのパスは出さない
    text = json.dumps(health, ensure_ascii=False)
    assert ".onnx" not in text and str(tmp_path) not in text


def test_server_serves_the_switched_model_to_the_pwa(settings, tmp_path):
    """PWA のブラウザ内検出には、サーバーが今使っているモデルを配る。差し替えたら替わる (#40)。"""
    body = model_bytes("v2")
    updater, _ = make_updater(settings, json_response(manifest(body)), FakeResponse(body))
    pipeline = make_pipeline(updater.load_initial(), tmp_path)
    # 起動したときの手元のモデル (MODEL_PATH) は、読み込んだときの SHA-256 を覚える
    local_sha = sha256(settings.model_path.read_bytes())
    assert updater.current.sha256 == local_sha
    web = tmp_path / "web"
    (web / "vendor" / "ort").mkdir(parents=True)

    with TestClient(create_app(settings, pipeline, web, updater=updater)) as client:
        deadline = time.monotonic() + 5
        while (info := client.get("/vendor/model.json").json())["source"] != "release":
            assert info["url"] == f"../api/model/local-{local_sha[:16]}.onnx"
            assert time.monotonic() < deadline, "切り替わりません"
            time.sleep(0.02)
        assert info == {
            "names": ["Home", "Poop"], "target_classes": ["Poop"], "source": "release",
            "name": "poop-test", "version": 2, "label": "試験用 v2", "sha256": sha256(body),
            "url": "models/poop-test-v2.onnx",
        }
        assert client.get("/vendor/models/poop-test-v2.onnx").content == body
        # 前の手元のモデルは、もう配らない
        assert client.get(f"/api/model/local-{local_sha[:16]}.onnx").status_code == 404


def test_server_with_update_off_does_not_start_the_task(settings, tmp_path):
    off = settings.model_copy(update={"model_update": "off"})
    updater, session = make_updater(off)
    pipeline = make_pipeline(updater.load_initial(), tmp_path)
    with TestClient(create_app(off, pipeline, None, updater=updater)) as client:
        assert client.get("/api/health").json()["model"]["source"] == "local"
    assert session.calls == []


# --- 本物のモデル (同梱の poop.onnx) ---


def test_downloaded_onnx_is_loaded_and_wrapped_with_env_tiles(tmp_path):
    body = POOP_ONNX.read_bytes()
    s = Settings(_env_file=None, model_update="auto", model_path=tmp_path / "none.onnx",
                 target_classes=["Poop"], model_update_dir=tmp_path / "models",
                 detect_tile_cols=4, detect_tile_rows=2)
    updater = ModelUpdater(s, session=FakeSession(json_response(manifest(body)),
                                                  FakeResponse(body)))
    detector = updater.load_initial()  # MODEL_PATH がないので、起動時に取得する
    assert isinstance(detector, TiledDetector)  # .env のタイルの分け方で包み直す
    assert (detector.cols, detector.rows) == (4, 2)
    assert detector.class_names == ["Home", "Poop"]
    assert detector.detect(np.zeros((480, 640, 3), dtype=np.uint8)) == []


def test_real_onnx_with_a_different_input_size_is_not_switched(tmp_path):
    # 同梱の poop.onnx は入力が 640 固定。INPUT_SIZE=320 では、推論で INVALID_ARGUMENT になる
    body = POOP_ONNX.read_bytes()
    s = Settings(_env_file=None, model_update="auto", model_path=tmp_path / "none.onnx",
                 target_classes=["Poop"], model_update_dir=tmp_path / "models", input_size=320)
    updater = ModelUpdater(s, session=FakeSession(json_response(manifest(body)),
                                                  FakeResponse(body)))
    assert updater.prepare() is None
    assert updater.current.source == "local"
    assert files_in(tmp_path / "models") == []


def test_create_app_from_settings_reports_the_local_model(tmp_path):
    s = Settings(_env_file=None, model_path=POOP_ONNX, target_classes=["Poop"],
                 web_camera_dir=tmp_path / "none", storage_dir=tmp_path / "cap")
    client = TestClient(create_app_from_settings(s, dry_run=True))
    health = client.get("/api/health").json()
    assert health["target_classes"] == ["Poop"]
    assert health["model"] == {"source": "local", "name": None, "version": None, "label": None}
