// web-camera/detector.js の純粋な関数のテスト。実行: node --test tests/web/detector.test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { createHash } from "node:crypto";

import {
  BrowserDetector, DetectorReleasedError, Gate, ModelMissingError, ModelTokenError, detectWindows, fetchModel,
  fetchModelInfo, letterboxInfo, mergeTiles, modelKey, modelUrl, nms, postprocess, pyRound, rgbaToTensor,
  sha256Hex, suppressContained, tileWindows,
} from "../../web-camera/detector.js";

const parity = JSON.parse(readFileSync(new URL("./fixtures/parity.json", import.meta.url)));

test("letterbox: 16:9 の画像は上下に余白", () => {
  // Python: scale=min(640/720, 640/1280)=0.5 → 640x360、top=round((640-360)/2-0.1)=140
  assert.deepEqual(letterboxInfo(1280, 720), { scale: 0.5, newW: 640, newH: 360, left: 0, top: 140 });
});

test("letterbox: 縦長は左右に余白", () => {
  assert.deepEqual(letterboxInfo(720, 1280), { scale: 0.5, newW: 360, newH: 640, left: 140, top: 0 });
});

test("rgbaToTensor: チャンネルごとに 0〜1 で並べ替える", () => {
  const rgba = new Uint8ClampedArray([255, 0, 0, 255, 0, 255, 0, 255, 0, 0, 255, 255, 51, 102, 153, 255]);
  const t = rgbaToTensor(rgba, 2);
  assert.deepEqual([...t.slice(0, 4)].map((v) => +v.toFixed(2)), [1, 0, 0, 0.2]);   // R
  assert.deepEqual([...t.slice(4, 8)].map((v) => +v.toFixed(2)), [0, 1, 0, 0.4]);   // G
  assert.deepEqual([...t.slice(8, 12)].map((v) => +v.toFixed(2)), [0, 0, 1, 0.6]);  // B
});

test("nms: 重なる低スコアを消し、離れたものは残す", () => {
  const boxes = [[0, 0, 100, 100], [5, 5, 105, 105], [300, 300, 400, 400]];
  assert.deepEqual(nms(boxes, [0.9, 0.8, 0.7], 0.45), [0, 2]);
});

for (const [n, c] of parity.cases.entries()) {
  test(`Python 版と同じ検出結果 #${n} (${c.frame.join("x")}, 対象 ${c.targets ?? "すべて"})`, () => {
    const got = postprocess(Float32Array.from(c.data), 2, c.anchors,
      { scale: c.letterbox.scale, left: c.letterbox.left, top: c.letterbox.top },
      c.frame[0], c.frame[1],
      { names: parity.names, conf: 0.5, iou: 0.45, targets: c.targets ? new Set(c.targets) : null });
    assert.ok(c.expected.length > 0, "検出が 0 件では比較にならない");
    assert.equal(got.length, c.expected.length);
    for (const [i, e] of c.expected.entries()) {
      assert.equal(got[i].label, e.label);
      assert.ok(Math.abs(got[i].confidence - e.confidence) < 1e-6);
      assert.deepEqual(got[i].box, e.box);
    }
  });
}

test("pyRound: ちょうど .5 は偶数へ丸める (Python の round と同じ)", () => {
  assert.deepEqual([0.5, 1.5, 2.5, 3.5, 2.4, 2.6, -2.5].map(pyRound), [0, 2, 2, 4, 2, 3, -2]);
});

for (const c of parity.tiles) {
  const [w, h] = c.frame;
  const full = c.full ? "、範囲全体も" : "";
  test(`タイルの分け方とまとめ方が Python 版と同じ (${w}x${h}、${c.cols}x${c.rows}、重なり ${c.overlap}${full})`, () => {
    const windows = detectWindows(w, h, c);
    assert.deepEqual(windows, c.windows);
    const got = mergeTiles(windows, c.per_tile, 0.45);
    assert.ok(c.expected.length < c.per_tile.flat().length, "重なりでまとめられるものがないと比べにならない");
    assert.equal(got.length, c.expected.length);
    for (const [i, e] of c.expected.entries()) {
      assert.equal(got[i].label, e.label);
      assert.equal(got[i].confidence, e.confidence);
      assert.deepEqual(got[i].box, e.box);
    }
  });
}

test("detectWindows: 範囲全体は、タイルに分けたときだけ最後に足す", () => {
  const tiles = tileWindows(3840, 2160, 4, 2, 0.2);
  assert.deepEqual(detectWindows(3840, 2160, { cols: 4, rows: 2 }), tiles);
  assert.deepEqual(detectWindows(3840, 2160, { cols: 4, rows: 2, full: true }), [...tiles, [0, 0, 3840, 2160]]);
  assert.deepEqual(detectWindows(1280, 720, { full: true }), [[0, 0, 1280, 720]]); // 分けないなら足さない
});

test("suppressContained: 確信度の高い枠に、面積の 7 割より多くが含まれる枠を消す (detector.py と同じ例)", () => {
  const d = (confidence, box) => ({ label: "Poop", confidence, box });
  const whole = d(0.9, [0, 0, 100, 100]);
  const part = d(0.6, [0, 0, 40, 100]); // 全体の枠の中の一部分: 消す
  const halfOut = d(0.8, [60, 0, 160, 100]); // 面積の 4 割しか重ならない: 残す
  const edge = d(0.7, [160, 0, 190, 100]); // 隣に接するだけ: 残す
  assert.deepEqual(suppressContained([part, whole, halfOut, edge]), [whole, halfOut, edge]);
  const seven = d(0.5, [30, 0, 130, 100]); // halfOut とちょうど 7 割重なる: 残す
  assert.deepEqual(suppressContained([halfOut, seven]), [halfOut, seven]);
  const surePart = d(0.95, [0, 0, 40, 100]); // 一部分の枠の確信度が高ければ、全体の枠のほうを消す
  assert.deepEqual(suppressContained([whole, surePart]), [surePart]);
  assert.deepEqual(suppressContained([]), []);
});

test("tileWindows: 大きさが 0 の画像は分けられない", () => {
  assert.throws(() => tileWindows(0, 10, 2, 2), /大きさが 0/);
});

test("Gate: 2 回続けて見つけたら知らせ、クールダウン中は黙る", () => {
  let now = 0;
  const gate = new Gate({ minHits: 2, cooldownSec: 60, clock: () => now });
  assert.deepEqual(gate.update(["Poop"]), []);          // 1 回目はまだ
  assert.deepEqual(gate.update(["Poop"]), ["Poop"]);    // 2 回目で知らせる
  now = 30;
  assert.deepEqual(gate.update(["Poop"]), []);          // クールダウン中
  now = 61;
  assert.deepEqual(gate.update(["Poop"]), ["Poop"]);    // 明けたらまた
});

test("Gate: 時刻を渡すと、clock() ではなくその時刻で判定する (録画のコマの再生位置)", () => {
  const gate = new Gate({ minHits: 2, cooldownSec: 60, clock: () => 0 });
  assert.deepEqual(gate.update(["Poop"], 0), []);
  assert.deepEqual(gate.update(["Poop"], 1), ["Poop"]);  // 1 秒の時点で知らせた
  assert.deepEqual(gate.update(["Poop"], 30), []);       // クールダウン中
  assert.deepEqual(gate.update(["Poop"], 61), ["Poop"]); // 明けた (clock() の 0 で数えると、まだクールダウン中)
});

test("Gate: 途切れたら連続を数え直す", () => {
  const gate = new Gate({ minHits: 2, cooldownSec: 0, clock: () => 0 });
  gate.update(["Poop"]);
  gate.update([]);                                       // 途切れた
  assert.deepEqual(gate.update(["Poop"]), []);
  assert.deepEqual(gate.update(["Poop"]), ["Poop"]);
});

// BrowserDetector はブラウザ (canvas) が要るので、推論の順番だけを _detect の差し替えで確かめる
function fakeDetector(steps) {
  const det = Object.create(BrowserDetector.prototype);
  det.idle = Promise.resolve();
  det.released = false;
  det.active = 0;
  det.maxActive = 0;
  det._detect = async (n) => {
    det.active++;
    det.maxActive = Math.max(det.maxActive, det.active);
    steps.push(`start ${n}`);
    await new Promise((r) => setTimeout(r, 5));
    steps.push(`end ${n}`);
    det.active--;
    if (n === "bad") throw new Error("推論に失敗");
    return n;
  };
  return det;
}

test("BrowserDetector: 推論は受け付けた順に 1 つずつ行う", async () => {
  const steps = [];
  const det = fakeDetector(steps);
  const results = await Promise.all([det.detect(1), det.detect(2), det.detect(3)]);
  assert.deepEqual(results, [1, 2, 3]);
  assert.equal(det.maxActive, 1);
  assert.deepEqual(steps, ["start 1", "end 1", "start 2", "end 2", "start 3", "end 3"]);
});

test("BrowserDetector: 推論が失敗しても次の推論は行う", async () => {
  const det = fakeDetector([]);
  const bad = det.detect("bad");
  const next = det.detect(2);
  await assert.rejects(bad, /推論に失敗/);
  assert.equal(await next, 2);
});

test("BrowserDetector: release() は受け付けた推論が終わってから解放する", async () => {
  const det = fakeDetector([]);
  let activeAtRelease = null;
  det.session = { release: async () => { activeAtRelease = det.active; } };
  const runs = [det.detect(1), det.detect(2)];
  await det.release();
  assert.equal(activeAtRelease, 0);
  assert.deepEqual(await Promise.all(runs), [1, 2]);
});

test("BrowserDetector: release() を呼んだあとの detect() は DetectorReleasedError (新しい検出器でやり直す)", async () => {
  const steps = [];
  const det = fakeDetector(steps);
  let released = 0;
  det.session = { release: async () => { released++; } };
  const before = det.detect(1); // 解放の前に受け付けた推論は、最後まで行う
  const releasing = det.release();
  await assert.rejects(det.detect(2), DetectorReleasedError); // 解放を待つ間も、受け付けない
  await releasing;
  await det.release(); // 2 回目は何もしない
  assert.equal(await before, 1);
  assert.equal(released, 1);
  assert.deepEqual(steps, ["start 1", "end 1"]);
});

test("BrowserDetector: exclusive() は、受け付けた推論が終わってから行い、終わるまで次の推論を始めない", async () => {
  const steps = [];
  const det = fakeDetector(steps);
  const first = det.detect(1);
  const other = det.exclusive(async () => {
    steps.push("check start");
    await new Promise((r) => setTimeout(r, 5));
    steps.push("check end");
    throw new Error("試しの推論に失敗");
  });
  const second = det.detect(2); // 失敗しても、次の推論は行う
  assert.equal(await first, 1);
  await assert.rejects(other, /試しの推論/);
  assert.equal(await second, 2);
  assert.deepEqual(steps, ["start 1", "end 1", "check start", "check end", "start 2", "end 2"]);
});

test("BrowserDetector: check() は 1 回試しに推論し、失敗したら例外 (差し替える前に確かめる)", async () => {
  const det = fakeDetector([]);
  const seen = [];
  det._detect = async (source, sw, sh) => { seen.push([source.name, sw, sh]); return { detections: [] }; };
  await det.check({ name: "blank", width: 64, height: 64 });
  assert.deepEqual(seen, [["blank", 64, 64]]);
  // 入力の大きさが固定のモデル: セッションは作れても、推論で失敗する
  det._detect = async () => { throw new Error("Got invalid dimensions for input: images"); };
  await assert.rejects(det.check({ width: 64, height: 64 }), /invalid dimensions/);
});

test("fetchModelInfo: model.json がない (404)・HTML が返った (静的ホスティング) ときは ModelMissingError", async () => {
  const reply = (status, body) => async () => new Response(body, { status });
  const info = { names: ["Home", "Poop"], target_classes: ["Poop"] };
  assert.deepEqual(await fetchModelInfo("vendor/model.json", reply(200, JSON.stringify(info))), info);
  await assert.rejects(fetchModelInfo("vendor/model.json", reply(404, "Not Found")), ModelMissingError);
  await assert.rejects(fetchModelInfo("vendor/model.json", reply(200, "<!doctype html>")), ModelMissingError);
  // ほかの失敗 (サーバーのエラー・通信できない) は、モデルがないとは決めない
  const err = await fetchModelInfo("vendor/model.json", reply(500, "")).catch((e) => e);
  assert.ok(!(err instanceof ModelMissingError));
  assert.match(err.message, /500/);
  await assert.rejects(fetchModelInfo("x", async () => { throw new TypeError("Failed to fetch"); }), TypeError);
});

// ---------- 版ごとのモデル (#40) ----------

const BASE = "https://poop.example/cam/";
const BODY = new TextEncoder().encode("fake-onnx-model");
const DIGEST = createHash("sha256").update(BODY).digest("hex");

/** 呼ばれた URL と options を記録し、path → [status, body] で答える fetch。 */
function fakeFetch(routes) {
  const calls = [];
  const fetchImpl = async (url, options = {}) => {
    calls.push({ url, options });
    const [status, body] = routes[new URL(url).pathname] ?? [404, "Not Found"];
    return new Response(body, { status });
  };
  return { calls, fetchImpl };
}

test("fetchModelInfo: 版が変わったことに気づけるように、毎回取りに行く (cache: no-store)", async () => {
  const { calls, fetchImpl } = fakeFetch({ "/cam/vendor/model.json": [200, "{}"] });
  await fetchModelInfo(`${BASE}vendor/model.json`, fetchImpl);
  assert.equal(calls[0].options.cache, "no-store");
});

test("modelUrl: model.json の場所から解決する。url のない古い model.json は model.onnx", () => {
  const at = (info) => modelUrl(info, "vendor/model.json", BASE).href;
  assert.equal(at({ url: "models/poop-overhead-v2.onnx" }), `${BASE}vendor/models/poop-overhead-v2.onnx`);
  // サーバーの手元のモデルは api/ の下 (トークンが要る)
  assert.equal(at({ url: "../api/model/local-0123456789abcdef.onnx" }), `${BASE}api/model/local-0123456789abcdef.onnx`);
  assert.equal(at({ names: ["Home", "Poop"] }), `${BASE}vendor/model.onnx`);
  assert.equal(at({ url: "" }), `${BASE}vendor/model.onnx`);
  // ほかのサイトは読まない
  assert.throws(() => at({ url: "https://evil.example/m.onnx" }), /ほかのサイト/);
  assert.throws(() => at({ url: "//evil.example/m.onnx" }), /ほかのサイト/);
});

test("modelKey: SHA-256・場所・知らせる対象のどれかが変われば、別の版", () => {
  const v1 = { sha256: "a", url: "models/p-v1.onnx", target_classes: ["Poop"], label: "表示名" };
  assert.equal(modelKey(v1), modelKey({ ...v1, label: "別の表示名" }));
  assert.notEqual(modelKey(v1), modelKey({ ...v1, sha256: "b" }));
  assert.notEqual(modelKey(v1), modelKey({ ...v1, url: "models/p-v2.onnx" }));
  assert.notEqual(modelKey(v1), modelKey({ ...v1, target_classes: ["Poop", "Home"] }));
  assert.equal(modelKey(null), modelKey({}));
});

test("sha256Hex: 16 進の SHA-256", async () => {
  assert.equal(await sha256Hex(BODY), DIGEST);
});

test("fetchModel: 取得して、SHA-256 が model.json と同じかを確かめる", async () => {
  const info = { url: "models/p-v2.onnx", sha256: DIGEST };
  const { calls, fetchImpl } = fakeFetch({ "/cam/vendor/models/p-v2.onnx": [200, BODY] });
  const bytes = await fetchModel(info, "vendor/model.json", { token: "s3cret", fetchImpl, base: BASE });
  assert.deepEqual([...bytes], [...BODY]);
  assert.equal(calls[0].url, `${BASE}vendor/models/p-v2.onnx`);
  assert.deepEqual(calls[0].options.headers, {}); // 公開した版には、トークンを送らない
  // 組み合わせがずれていたら (別の版のモデルが返った) 使わない
  await assert.rejects(
    fetchModel({ ...info, sha256: "0".repeat(64) }, "vendor/model.json", { fetchImpl, base: BASE }),
    /model\.json と違います/,
  );
});

test("fetchModel: サーバーの手元のモデル (api/ の下) だけ、トークンを送る。401・404 は分けて知らせる", async () => {
  const info = { url: "../api/model/local-0123456789abcdef.onnx", sha256: DIGEST };
  const path = "/cam/api/model/local-0123456789abcdef.onnx";
  let { calls, fetchImpl } = fakeFetch({ [path]: [200, BODY] });
  await fetchModel(info, "vendor/model.json", { token: "s3cret", fetchImpl, base: BASE });
  assert.deepEqual(calls[0].options.headers, { Authorization: "Bearer s3cret" });

  ({ fetchImpl } = fakeFetch({ [path]: [401, "{}"] }));
  const noToken = await fetchModel(info, "vendor/model.json", { fetchImpl, base: BASE }).catch((e) => e);
  assert.ok(noToken instanceof ModelTokenError);
  assert.equal(noToken.hasToken, false);
  const wrong = await fetchModel(info, "vendor/model.json", { token: "x", fetchImpl, base: BASE }).catch((e) => e);
  assert.equal(wrong.hasToken, true);

  ({ fetchImpl } = fakeFetch({}));
  await assert.rejects(fetchModel(info, "vendor/model.json", { fetchImpl, base: BASE }), ModelMissingError);
  ({ fetchImpl } = fakeFetch({ [path]: [503, ""] }));
  await assert.rejects(fetchModel(info, "vendor/model.json", { fetchImpl, base: BASE }), /503/);
});
