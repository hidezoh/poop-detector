// web-camera/detector.js の純粋な関数のテスト。実行: node --test tests/web/detector.test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { Gate, letterboxInfo, nms, postprocess, rgbaToTensor } from "../../web-camera/detector.js";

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

test("Gate: 途切れたら連続を数え直す", () => {
  const gate = new Gate({ minHits: 2, cooldownSec: 0, clock: () => 0 });
  gate.update(["Poop"]);
  gate.update([]);                                       // 途切れた
  assert.deepEqual(gate.update(["Poop"]), []);
  assert.deepEqual(gate.update(["Poop"]), ["Poop"]);
});
