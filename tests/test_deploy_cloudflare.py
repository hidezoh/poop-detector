"""公開版の PWA の設定 (deploy/cloudflare/) と、公開のワークフロー (deploy-pwa.yml) のテスト。

Cloudflare には公開しない。公開用のフォルダは、偽の vendor/ で作る。
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from poopcam.server import PWA_HEADERS

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy" / "cloudflare"
BUILD = DEPLOY / "build-site.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "deploy-pwa.yml"
sys.path.insert(0, str(ROOT / "scripts"))
import check_pwa  # noqa: E402


def load_jsonc(path: Path):
    # 行全体のコメント (//) だけを取り除く (値の中の // は使っていない)
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines()
             if not ln.lstrip().startswith("//")]
    return json.loads("\n".join(lines))


def test_headers_match_server():
    """_headers は、サーバーが PWA に付けるヘッダーとそろえる。

    Cache-Control だけは付けない (Cloudflare の既定 public, max-age=0, must-revalidate に任せる)。
    """
    headers = check_pwa.parse_headers_file((DEPLOY / "_headers").read_text(encoding="utf-8"))
    server = {k: v for k, v in PWA_HEADERS.items() if k != "Cache-Control"}
    assert headers == server


def test_wrangler_config():
    cfg = load_jsonc(DEPLOY / "wrangler.jsonc")
    assert cfg["name"] == "poop-camera"
    assert cfg["assets"] == {"directory": "./site", "not_found_handling": "none"}
    assert cfg["workers_dev"] is True
    assert cfg["preview_urls"] is False
    assert "main" not in cfg  # 静的アセットだけ (Worker のスクリプトを持たない)


MODEL_URL = "models/poop-test-v3.onnx"


def fake_vendor(root: Path, **model_json) -> Path:
    vendor = root / "vendor"
    (vendor / "ort").mkdir(parents=True)
    (vendor / "models").mkdir()
    (vendor / "ort" / "ort-wasm-simd-threaded.wasm").write_bytes(b"\0asm")
    info = {"source": "release", "name": "poop-test", "version": 3, "url": MODEL_URL}
    info.update(model_json)
    (vendor / "model.json").write_text(json.dumps(info), encoding="utf-8")
    (vendor / MODEL_URL).write_bytes(b"model")
    # 前の版・取得の途中のファイル・以前の置き場所は入れない (model.json が指すものだけ)
    (vendor / "models" / "poop-test-v2.onnx").write_bytes(b"old")
    (vendor / "models" / "poop-test-v4.onnx.new").write_bytes(b"half")
    (vendor / "model.onnx").write_bytes(b"legacy")
    return vendor


def build(tmp_path, vendor):
    return subprocess.run(["bash", str(BUILD), str(tmp_path / "work"), str(vendor)],
                          capture_output=True, text=True, check=False)


def test_build_site(tmp_path):
    vendor = fake_vendor(tmp_path)
    work = tmp_path / "work"
    r = build(tmp_path, vendor)
    assert r.returncode == 0, r.stderr
    site = work / "site"
    # web-camera/ は HEAD のコミットから取り出す
    tracked = subprocess.run(["git", "-C", str(ROOT), "ls-tree", "-r", "--name-only", "HEAD",
                              "web-camera"], capture_output=True, text=True, check=True)
    expected = {p.removeprefix("web-camera/") for p in tracked.stdout.split()}
    expected |= {"_headers", "vendor/model.json", f"vendor/{MODEL_URL}",
                 "vendor/ort/ort-wasm-simd-threaded.wasm"}
    actual = {str(p.relative_to(site)) for p in site.rglob("*") if p.is_file()}
    assert actual == expected
    assert (site / "_headers").read_bytes() == (DEPLOY / "_headers").read_bytes()
    assert (work / "wrangler.jsonc").read_bytes() == (DEPLOY / "wrangler.jsonc").read_bytes()
    assert sorted(p.name for p in work.iterdir()) == ["site", "wrangler.jsonc"]


@pytest.mark.parametrize(("model_json", "message"), [
    # 手元のモデル (prepare_web.py --model) は、家の映像から作ったものがあるので公開しない
    ({"source": "local", "name": None, "version": None,
      "url": "models/local-0123456789abcdef.onnx"}, "一覧ファイルの版ではありません"),
    ({"url": None}, "url が"),  # 以前の prepare_web.py で作った vendor/
    ({"url": "../../secret.onnx"}, "url が"),
    ({"url": "models/poop-test-v9.onnx"}, "vendor/models/poop-test-v9.onnx がありません"),
])
def test_build_site_refuses_bad_model(tmp_path, model_json, message):
    r = build(tmp_path, fake_vendor(tmp_path, **model_json))
    assert r.returncode == 1
    assert message in r.stderr
    assert not (tmp_path / "work").exists()


def test_build_site_refuses_non_empty_dir(tmp_path):
    vendor = fake_vendor(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    (work / "old.txt").write_text("前の公開の残り", encoding="utf-8")
    r = subprocess.run(["bash", str(BUILD), str(work), str(vendor)],
                       capture_output=True, text=True, check=False)
    assert r.returncode == 1
    assert "空ではありません" in r.stderr


def test_build_site_needs_vendor(tmp_path):
    r = subprocess.run(["bash", str(BUILD), str(tmp_path / "work"), str(tmp_path / "none")],
                       capture_output=True, text=True, check=False)
    assert r.returncode == 1
    assert "prepare_web.py" in r.stderr


# --- ワークフロー ---


@pytest.fixture(scope="module")
def workflow():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def uses_secrets(node) -> bool:
    return bool(re.search(r"\$\{\{\s*secrets\.", yaml.safe_dump(node, allow_unicode=True)))


def triggers(wf):
    # PyYAML は on を真偽値 True として読む
    return wf.get("on", wf.get(True))


def test_workflow_triggers(workflow):
    on = triggers(workflow)
    assert on["push"]["branches"] == ["main"]
    assert "workflow_dispatch" in on
    # main への push と PR で、同じファイルを見張る
    assert on["push"]["paths"] == on["pull_request"]["paths"]
    for path in ("models/latest.json", "web-camera/**", "deploy/cloudflare/**"):
        assert path in on["push"]["paths"]


def test_workflow_deploy_only_on_main(workflow):
    deploy = workflow["jobs"]["deploy"]
    assert "github.event_name != 'pull_request'" in deploy["if"]
    assert "github.ref == 'refs/heads/main'" in deploy["if"]
    assert deploy["environment"] == "cloudflare"
    assert deploy["needs"] == "check"
    # PR の確認のジョブは、secret を使わない
    assert not uses_secrets(workflow["jobs"]["check"])


def test_workflow_skips_without_secrets(workflow):
    """secret がないときに飛ばす: 最初の手順のあとは、すべて secret があるときだけ動く。"""
    first, *rest = workflow["jobs"]["deploy"]["steps"]
    assert first["id"] == "secrets"
    assert "ready=false" in first["run"]
    assert all(step.get("if") == "steps.secrets.outputs.ready == 'true'" for step in rest)
    # secret の値は、公開する手順にだけ渡す (最初の手順は、あるかどうかだけを見る)
    assert re.findall(r"secrets\.\w+ != ''", yaml.safe_dump(first, allow_unicode=True))
    for step in rest:
        assert uses_secrets(step) == step.get("name", "").startswith("公開する (wrangler deploy")


def test_actions_pinned_by_sha():
    """使う Actions は、コミットの SHA で固定する (ローカルの ./.github/actions は除く)。"""
    files = [*ROOT.glob(".github/workflows/*.yml"), *ROOT.glob(".github/actions/*/action.yml")]
    uses = []
    for f in files:
        uses += re.findall(r"uses:\s*([^\s#]+)", f.read_text(encoding="utf-8"))
    remote = [u for u in uses if not u.startswith("./")]
    assert remote
    for u in remote:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+(/[\w./-]+)?@[0-9a-f]{40}", u), u
