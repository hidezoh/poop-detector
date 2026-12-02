// web-camera/alarm.js のテスト。時計とタイマーを偽物にして進め、鳴らす・止めるの移り変わりを確かめる。
// 実行: node --test tests/web/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import {
  Alarm, CLEAR_SEC, IDLE, RINGING, SILENCED, clearSecFor, targetLabels,
} from "../../web-camera/alarm.js";

const flush = () => new Promise((resolve) => setImmediate(resolve));

/** 時計とタイマーの偽物。advance(秒) で時計を進め、その間に来るタイマーを時刻の順に動かす。 */
class FakeTime {
  constructor() {
    this.t = 0;
    this.queue = [];
    this.seq = 0;
  }

  now = () => this.t;

  setTimeout = (fn, ms) => {
    const id = ++this.seq;
    this.queue.push({ id, at: this.t + ms / 1000, fn });
    return id;
  };

  clearTimeout = (id) => {
    this.queue = this.queue.filter((x) => x.id !== id);
  };

  async advance(sec) {
    const end = this.t + sec;
    for (;;) {
      await flush(); // 鳴らす処理 (Promise) の続きを先に済ませる
      this.queue.sort((a, b) => a.at - b.at || a.id - b.id);
      const next = this.queue[0];
      if (!next || next.at > end + 1e-9) break;
      this.queue.shift();
      this.t = next.at;
      next.fn();
    }
    this.t = end;
    await flush();
  }

  /** sec 秒のあいだ、every 秒ごとに検出の結果を渡す (found(t) が true なら見つけた)。 */
  async feed(alarm, sec, every, found) {
    for (let i = 0; i < Math.round(sec / every); i++) {
      await this.advance(every);
      alarm.update(found(this.t));
    }
  }
}

/** 鳴らした時刻と止めた時刻を記録する Alarm を作る。 */
function setup({ duration = 0.8, clearSec = CLEAR_SEC, ring } = {}) {
  const time = new FakeTime();
  const rings = [];
  const stops = [];
  const changes = [];
  const alarm = new Alarm({
    clearSec,
    clock: time.now,
    now: time.now,
    timers: time,
    ring: ring ?? (async () => {
      rings.push(time.t);
      return { duration, stop: () => stops.push(time.t) };
    }),
    onChange: (state) => changes.push(state),
  });
  return { time, alarm, rings, stops, changes };
}

test("clearSecFor: 最後に見つけてから 10 秒。検出の間隔が長いときは 3 回分", () => {
  assert.equal(clearSecFor(3), 10);
  assert.equal(clearSecFor(1), 10);
  assert.equal(clearSecFor(5), 15);
  assert.equal(clearSecFor(20), 60);
  assert.equal(clearSecFor(undefined), 10);
});

test("targetLabels: 対象のクラスだけ (重ならない)。対象が分からないときは通知の判定に従う", () => {
  const r = {
    detections: [{ label: "Poop" }, { label: "person" }, { label: "Poop" }],
    notified: [],
  };
  assert.deepEqual(targetLabels(r, new Set(["Poop"])), ["Poop"]);
  assert.deepEqual(targetLabels(r, new Set(["dog"])), []);
  // TARGET_CLASSES が空のサーバーは、すべてのクラスを返す。何にでも鳴らさないように、検出では決めない
  assert.deepEqual(targetLabels(r, new Set()), []);
  assert.deepEqual(targetLabels(r, null), []);
  assert.deepEqual(targetLabels({ ...r, notified: ["person"] }, new Set()), ["person"]);
});

test("見つけたら、すぐ鳴り始める", async () => {
  const { time, alarm, rings, changes } = setup();
  assert.equal(alarm.state, IDLE);
  assert.equal(alarm.update(false), IDLE);
  assert.deepEqual(rings, []);
  await time.advance(3);
  assert.equal(alarm.update(true), RINGING);
  await time.advance(0);
  assert.deepEqual(rings, [3]);
  assert.deepEqual(changes, [RINGING]);
});

test("見つかり続ける間は、音の長さ + 1 秒ごとに鳴り続ける。1 コマだけ見落としても止まらない", async () => {
  const { time, alarm, rings, stops } = setup({ duration: 0.8 });
  alarm.update(true);
  // 3 秒ごとの検出で 60 秒。4 回に 1 回は見落とす (9 秒目、21 秒目…)
  await time.feed(alarm, 60, 3, (t) => t % 12 !== 9);
  assert.equal(alarm.state, RINGING);
  assert.deepEqual(stops, []);
  // 間隔は 0.8 + 1 = 1.8 秒 (確かめる間隔 0.25 秒の分だけ遅れることがある)
  const gaps = rings.slice(1).map((t, i) => t - rings[i]);
  assert.ok(gaps.every((g) => g >= 1.8 - 1e-9 && g <= 1.8 + 0.25 + 1e-9), String(gaps));
  assert.ok(rings.length >= 28, `鳴らした回数 ${rings.length}`);
});

test("見えなくなって 10 秒たつと止まる (今鳴っている音も止め、もう鳴らさない)", async () => {
  const { time, alarm, rings, stops, changes } = setup({ duration: 3.6 });
  alarm.update(true);
  await time.feed(alarm, 6, 3, () => true); // 6 秒目に最後に見つける
  await time.feed(alarm, 9, 3, () => false); // 9・12・15 秒目は見つからない
  assert.equal(alarm.state, RINGING);
  await time.advance(0.75); // 15.75 秒: まだ 10 秒たっていない
  assert.equal(alarm.state, RINGING);
  await time.advance(0.25); // 16 秒 = 最後に見つけてから 10 秒
  assert.equal(alarm.state, IDLE);
  assert.deepEqual(stops, [16]);
  assert.deepEqual(changes, [RINGING, IDLE]);
  const n = rings.length;
  await time.feed(alarm, 30, 3, () => false);
  assert.equal(rings.length, n);
});

test("検出の結果が届かなくても (サーバーにつながらない)、最後に見つけた時刻から数えて止まる", async () => {
  const { time, alarm, rings } = setup({ duration: 0.8 });
  alarm.update(true);
  await time.advance(9.9);
  assert.equal(alarm.state, RINGING);
  await time.advance(0.25);
  assert.equal(alarm.state, IDLE);
  const n = rings.length;
  await time.advance(30);
  assert.equal(rings.length, n);
});

test("止めると、すぐ音が止まり、見つかり続ける間は鳴らない。見えなくなってから見つけたら、また鳴る", async () => {
  const { time, alarm, rings, stops, changes } = setup({ duration: 3.6 });
  alarm.update(true);
  await time.advance(2);
  assert.equal(alarm.silence(), SILENCED);
  assert.deepEqual(stops, [2]); // 鳴っている途中の音を止める
  const n = rings.length;
  await time.feed(alarm, 60, 3, () => true); // 見え続けている (同じフン)
  assert.equal(alarm.state, SILENCED);
  assert.equal(rings.length, n);
  await time.feed(alarm, 9, 3, () => false); // 片付けた
  assert.equal(alarm.state, SILENCED); // まだ 10 秒たっていない
  await time.feed(alarm, 3, 3, () => false);
  assert.equal(alarm.state, IDLE);
  assert.equal(rings.length, n);
  await time.feed(alarm, 3, 3, () => true); // 次のフン
  assert.equal(alarm.state, RINGING);
  assert.equal(rings.length, n + 1);
  assert.deepEqual(changes, [RINGING, SILENCED, IDLE, RINGING]);
});

test("止めたあと、見えなくなって 10 秒より前に見つけたら、同じフンとして鳴らさない", async () => {
  const { time, alarm, rings } = setup();
  alarm.update(true);
  alarm.silence();
  const n = rings.length;
  await time.feed(alarm, 9, 3, () => false); // 犬が上に立って隠れた
  alarm.update(true);
  assert.equal(alarm.state, SILENCED);
  await time.advance(5);
  assert.equal(rings.length, n);
});

test("止める操作は鳴動のときだけ (待機のときに押しても、次に見つけたら鳴る)", async () => {
  const { time, alarm, rings } = setup();
  assert.equal(alarm.silence(), IDLE);
  alarm.update(true);
  await time.advance(0);
  assert.equal(alarm.state, RINGING);
  assert.equal(rings.length, 1);
});

test("監視を止めると (reset)、音を止めて待機に戻り、次に見つけたら鳴る", async () => {
  const { time, alarm, rings, stops } = setup();
  alarm.update(true);
  await time.advance(1);
  alarm.reset();
  assert.equal(alarm.state, IDLE);
  assert.deepEqual(stops, [1]);
  const n = rings.length;
  await time.advance(10);
  assert.equal(rings.length, n);
  assert.equal(time.queue.length, 0); // 繰り返しのタイマーが残っていない
  alarm.silence();
  alarm.reset();
  alarm.update(true);
  assert.equal(alarm.state, RINGING);
});

test("鳴らす準備 (音声の読み込み) の間に止めたら、その音はすぐ止める", async () => {
  let resolve;
  const stopped = [];
  const { time, alarm } = setup({
    ring: () => new Promise((r) => { resolve = r; }),
  });
  alarm.update(true);
  alarm.silence();
  resolve({ duration: 1, stop: () => stopped.push(time.t) });
  await time.advance(0);
  assert.deepEqual(stopped, [0]);
});

test("鳴らせなくても (音声を取れない)、次の時刻にまた試す", async () => {
  const tries = [];
  const { time, alarm } = setup({
    ring: async () => {
      tries.push(time.t);
      throw new Error("音声を取得できません");
    },
  });
  alarm.update(true);
  await time.advance(3);
  assert.equal(alarm.state, RINGING);
  assert.deepEqual(tries, [0, 1, 2, 3]); // 長さ 0 + 1 秒ごと
});

test("選んだ動画: 見えなくなったかは再生位置で数える (鳴らす間隔は、別の時計)", async () => {
  const time = new FakeTime();
  let videoTime = 0;
  const alarm = new Alarm({
    clock: () => videoTime, now: time.now, timers: time,
    ring: async () => ({ duration: 0.8, stop() {} }),
  });
  alarm.update(true, 4.5); // 4.5 秒のコマで見つけた (結果は少しあとに届く)
  videoTime = 5;
  await time.advance(5);
  videoTime = 14.4;
  await time.advance(0.25);
  assert.equal(alarm.state, RINGING);
  videoTime = 14.5;
  await time.advance(0.25);
  assert.equal(alarm.state, IDLE);
});

test("届くのが遅れて、撮ってから 10 秒を過ぎたコマは、見つけたことにしない (表示と状態が食い違わない)", async () => {
  const time = new FakeTime();
  const changes = [];
  const rings = [];
  const alarm = new Alarm({
    clock: () => 12, now: time.now, timers: time,
    ring: async () => { rings.push(time.t); return { duration: 1, stop() {} }; },
    onChange: (state) => changes.push(state),
  });
  assert.equal(alarm.update(true, 0), IDLE); // 0 秒のコマの結果が、再生位置 12 秒で届いた
  await time.advance(1);
  assert.deepEqual(changes, []);
  assert.deepEqual(rings, []);
  assert.equal(alarm.update(true, 5), RINGING); // 7 秒前のコマなら、見つけたことにする
  assert.deepEqual(changes, [RINGING]);
});
