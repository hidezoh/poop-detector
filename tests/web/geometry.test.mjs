// web-camera/geometry.js のテスト。送る画像の大きさと、枠を画面に重ねる位置の計算。
// 値は、app.js から切り出す前の動き (ブラウザで確かめた結果) と同じにしてある。
// 実行: node --test tests/web/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import { tileWindows } from "../../web-camera/detector.js";
import {
  MIN_SIDE, UPLOAD_LIMIT_BYTES, boxToScreen, captureLongSide, labelPosition, nextCaptureSide,
  overlayTransform, scaledSize, tileSeams,
} from "../../web-camera/geometry.js";

test("captureLongSide: 自動なら、ファイルは元の大きさ (4K まで)、カメラは 960", () => {
  assert.equal(captureLongSide("auto", true, 3840), 3840); // 4K の動画
  assert.equal(captureLongSide("auto", true, 2868), 2868); // 画面写真はそのまま
  assert.equal(captureLongSide("auto", true, 8064), 3840); // 大きすぎる写真は 4K まで
  assert.equal(captureLongSide("auto", false, 1280), 960); // カメラ
  assert.equal(captureLongSide("auto", false, 640), 640); // 大きくはしない
  assert.equal(captureLongSide(1920, true, 3840), 1920); // 選んだ大きさ
  assert.equal(captureLongSide(3840, false, 1280), 1280);
});

test("scaledSize: 縦横の比を保って、長辺を合わせる", () => {
  assert.deepEqual(scaledSize(3840, 2160, 1920), [1920, 1080]);
  assert.deepEqual(scaledSize(2868, 1320, 1920), [1920, 884]); // 画面写真を 1920 に縮めたとき
  assert.deepEqual(scaledSize(1280, 720, 960), [960, 540]); // カメラ
  assert.deepEqual(scaledSize(720, 1280, 960), [540, 960]); // 縦長
});

test("nextCaptureSide: 4MB を超えたら 0.75 倍で作り直す (640 まで)", () => {
  const over = UPLOAD_LIMIT_BYTES + 1;
  assert.equal(nextCaptureSide(3840, over), 2880); // ノイズの 3840x2880 → 2880x2160
  assert.equal(nextCaptureSide(2880, over), 2160);
  assert.equal(nextCaptureSide(800, over), MIN_SIDE); // 640 より小さくはしない
  assert.equal(nextCaptureSide(MIN_SIDE, over), null); // もう縮められない
  assert.equal(nextCaptureSide(3840, UPLOAD_LIMIT_BYTES), null); // ちょうど上限は、そのまま送る
});

test("overlayTransform・boxToScreen: object-fit: contain の余白と倍率", () => {
  // 横長 (16:9) の映像を 400x300 に表示: 上下に余白
  const t = overlayTransform(400, 300, 1280, 720, 960);
  assert.equal(t.offX, 0);
  assert.equal(t.offY, (300 - 720 * (400 / 1280)) / 2);
  assert.equal(t.k, (1280 / 960) * (400 / 1280)); // 送った画像 (960) の座標 → 画面
  const b = boxToScreen([96, 54, 192, 108], t);
  assert.deepEqual(b, { x: 96 * t.k, y: t.offY + 54 * t.k, w: 96 * t.k, h: 54 * t.k });
  // 縦長の映像を横長に表示: 左右に余白
  const u = overlayTransform(400, 300, 720, 1280, 720);
  assert.equal(u.offY, 0);
  assert.equal(u.offX, (400 - 720 * (300 / 1280)) / 2);
});

test("labelPosition: 画面の端で切れないようにし、枠の上に置けないときは枠の中", () => {
  assert.deepEqual(labelPosition(100, 50, 55.5, 400), { x: 100, y: 28, w: 65.5 }); // 枠の上
  assert.deepEqual(labelPosition(100, 10, 55.5, 400), { x: 100, y: 10, w: 65.5 }); // 上に余裕がない
  assert.deepEqual(labelPosition(380, 50, 55.5, 400), { x: 400 - 65.5, y: 28, w: 65.5 }); // 右端
  assert.deepEqual(labelPosition(-5, 50, 55.5, 400), { x: 0, y: 28, w: 65.5 }); // 左端
});

test("ラベルの位置が、変更前のブラウザで描かれた位置と同じ", () => {
  // 画面写真を選んだとき、変更前の app.js は、枠の左上 (794.1, 538.6) に対して、
  // ラベルを (794.1, 516.6)、幅 65.5 で描いた (文字の幅は 55.5。画面の幅は 1280)
  assert.deepEqual(labelPosition(794.1, 538.6, 55.5, 1280), { x: 794.1, y: 516.6, w: 65.5 });
});

test("tileSeams: 隣り合うタイルが重なる帯 (列の境目は縦、行の境目は横)", () => {
  // 4K を 4x2 に分けたとき: タイルの幅は約 1129、高さは 1200 で、2 割ずつ重なる
  const seams = tileSeams(tileWindows(3840, 2160, 4, 2, 0.2), 4, 3840, 2160);
  assert.deepEqual(seams, [
    { vertical: true, box: [904, 0, 1129, 2160] },
    { vertical: true, box: [1807, 0, 2033, 2160] },
    { vertical: true, box: [2711, 0, 2936, 2160] },
    { vertical: false, box: [0, 960, 3840, 1200] },
  ]);
  assert.deepEqual(tileSeams([[0, 0, 1280, 720]], 1, 1280, 720), []); // 分けなければ帯はない
  assert.equal(tileSeams(tileWindows(1280, 720, 1, 3), 1, 1280, 720).every((s) => !s.vertical), true);
});
