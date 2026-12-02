// web-camera/format.js のテスト。画面に出す文字列が、app.js から切り出す前と同じかを確かめる。
// 実行: node --test tests/web/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import {
  alertText, backendName, boxLabel, displayLabel, fileVideoStateText, finishText, formatTime, foundText,
  imageResultText, isVideoFile, metricsText, silencedText, stopAlarmText, targetsText, tileText,
} from "../../web-camera/format.js";

test("formatTime: 分:秒 (秒は 2 桁、負や数でないものは 0:00)", () => {
  assert.deepEqual([0, 1.9, 59, 60, 61.5, 600, -3, NaN, undefined].map(formatTime),
    ["0:00", "0:01", "0:59", "1:00", "1:01", "10:00", "0:00", "0:00", "0:00"]);
});

test("displayLabel・boxLabel: Poop だけ 💩、ほかのクラスはそのまま", () => {
  assert.equal(displayLabel("Poop"), "💩");
  assert.equal(displayLabel("dog"), "dog");
  assert.equal(boxLabel({ label: "Poop", confidence: 0.805 }), "💩 81%");
  assert.equal(boxLabel({ label: "Home", confidence: 0.5 }), "Home 50%");
});

test("isVideoFile: MIME の型か、拡張子で見る", () => {
  const f = (type, name) => ({ type, name });
  assert.equal(isVideoFile(f("video/mp4", "a.mp4")), true);
  assert.equal(isVideoFile(f("", "rec.MOV")), true); // 型が空の端末でも拡張子で分かる
  assert.equal(isVideoFile(f("", "clip.webm")), true);
  assert.equal(isVideoFile(f("image/png", "a.png")), false);
  assert.equal(isVideoFile(f("", "a.jpg")), false);
});

test("backendName: webgpu だけ WebGPU、ほかは WebAssembly", () => {
  assert.deepEqual(["webgpu", "wasm", undefined].map(backendName), ["WebGPU", "WebAssembly", "WebAssembly"]);
});

test("tileText: タイルの分け方 (分けていなければ空)", () => {
  assert.equal(tileText({ cols: 4, rows: 2, full: true }), "タイル 4x2 + 全体");
  assert.equal(tileText({ cols: 3, rows: 2, full: false }), "タイル 3x2");
  assert.equal(tileText({ cols: 1, rows: 1, full: false }), "");
  assert.equal(tileText(undefined), "");
});

test("metricsText: ブラウザ内は実行環境とタイルの分け方、サーバーは往復の時間", () => {
  const det = { detections: [{}], inference_ms: 33 };
  const local = { ...det, local: true, backend: "WebGPU" };
  assert.equal(metricsText({ ...local, grid: { cols: 1, rows: 1, full: false } }), "検出 1 件 / 推論 33 ms (WebGPU、分割なし)");
  assert.equal(metricsText({ ...local, grid: { cols: 4, rows: 2, full: true } }), "検出 1 件 / 推論 33 ms (WebGPU、タイル 4x2 + 全体)");
  assert.equal(metricsText({ ...det, local: false }, 281.6), "検出 1 件 / 推論 33 ms / 往復 282 ms");
});

test("alertText: 選んだ動画はコマの再生位置で、カメラは時刻と「検出 / 通知」で書く", () => {
  const r = { notified: ["Poop"], videoTime: 6.9 };
  assert.equal(alertText(r, { fileVideo: true }),
    "🔔 動画の 0:06 で、通知の条件を満たしました (確認用なので送っていません): 💩");
  const now = new Date(2026, 11, 2, 9, 5, 7);
  const t = now.toLocaleTimeString();
  assert.equal(alertText({ notified: ["Poop", "dog"], local: false }, { fileVideo: false, now }), `🔔 ${t} に通知: 💩, dog`);
  assert.equal(alertText({ notified: ["Poop"], local: true }, { fileVideo: false, now }), `🔔 ${t} に検出: 💩`);
});

test("fileVideoStateText・finishText: 動画の途中と終わりの文", () => {
  const stats = { frames: 25, detected: 21, notified: 1, firstNotifiedAt: 0.4 };
  assert.equal(fileVideoStateText(12.3, 24.1, stats), "動画を検出中 0:12 / 0:24 (送ったコマ 25・検出あり 21)");
  assert.equal(finishText(stats), "動画の終わり: 送ったコマ 25、検出あり 21、通知の条件を満たした 1 回 (最初は 0:00)");
  assert.equal(finishText({ frames: 3, detected: 0, notified: 0, firstNotifiedAt: null }),
    "動画の終わり: 送ったコマ 3、検出あり 0、通知の条件を満たした 0 回");
});

test("imageResultText・targetsText", () => {
  assert.equal(imageResultText(1), "画像から 1 件検出しました (通知・音は出しません)");
  assert.equal(imageResultText(0), "画像からは検出されませんでした");
  assert.equal(targetsText({ target_classes: ["Poop"] }), "検出対象: Poop");
  assert.equal(targetsText({ names: ["Home", "Poop"] }), "検出対象: Home, Poop"); // 対象がなければ、全部の名前
  assert.equal(targetsText({ target_classes: [], names: [] }), "検出対象: すべて");
});

test("foundText: 鳴らし始めたときの文 (カメラは時刻、選んだ動画は再生位置)", () => {
  const now = new Date(2026, 11, 2, 9, 5, 7);
  assert.equal(foundText(["Poop"], { fileVideo: false, now }), `🔔 ${now.toLocaleTimeString()} に見つけました: 💩`);
  assert.equal(foundText(["Poop", "dog"], { fileVideo: true, videoTime: 72.4 }), "🔔 動画の 1:12 で見つけました: 💩, dog");
});

test("stopAlarmText: 止めるボタンの文字 (「鳴らさない」ではバイブと画面の表示だけ)", () => {
  assert.equal(stopAlarmText("zundamon"), "🔕 音を止める");
  assert.equal(stopAlarmText("siren"), "🔕 音を止める");
  assert.equal(stopAlarmText("off"), "🔕 知らせを止める");
});

test("silencedText: 止めたあとの文 (同じフンが見えている間は鳴らさない)", () => {
  const now = new Date(2026, 11, 2, 9, 5, 7);
  assert.equal(silencedText({ fileVideo: false, now }),
    `🔕 ${now.toLocaleTimeString()} に止めました。同じフンが見えている間は、もう鳴らしません`);
  assert.equal(silencedText({ fileVideo: true, videoTime: 5 }),
    "🔕 動画の 0:05 で止めました。同じフンが見えている間は、もう鳴らしません");
});
