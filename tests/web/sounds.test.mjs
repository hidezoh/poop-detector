// web-camera/sounds.js のテスト。Node には音がないので、AudioContext の偽物で、何をいつ鳴らすかを確かめる。
// 実行: node --test tests/web/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import { ALERT_SOUNDS, VOICE_FILES, playAlert } from "../../web-camera/sounds.js";

class FakeParam {
  constructor() { this.events = []; }
  setValueAtTime(v, t) { this.events.push(["set", v, t]); }
  linearRampToValueAtTime(v, t) { this.events.push(["linear", v, t]); }
  exponentialRampToValueAtTime(v, t) { this.events.push(["exp", v, t]); }
}

class FakeContext {
  constructor() {
    this.currentTime = 10;
    this.destination = { name: "speaker" };
    this.oscillators = [];
    this.sources = [];
    this.decoded = 0;
    this.resumed = 0;
  }
  async resume() { this.resumed++; }
  createOscillator() {
    const osc = { type: "sine", frequency: new FakeParam(), connect: (n) => n, start(t) { this.startAt = t; },
      stop(t) { if (t === undefined) this.stoppedNow = true; else this.stopAt = t; } };
    this.oscillators.push(osc);
    return osc;
  }
  createGain() { return { gain: new FakeParam(), connect: (n) => n }; }
  createBufferSource() {
    const src = { connect: (n) => { src.to = n; return n; }, start(t) { this.startAt = t; },
      stop() { this.stoppedNow = true; } };
    this.sources.push(src);
    return src;
  }
  decodeAudioData(data, ok) { this.decoded++; ok({ decodedFrom: data.byteLength, duration: 0.81 }); }
}

test("選べる音: 設定の値と、ずんだもんの音声ファイル", () => {
  assert.deepEqual(ALERT_SOUNDS, ["zundamon", "zundamon_nanoda", "siren", "alarm", "beep", "off"]);
  assert.equal(VOICE_FILES.zundamon, "sounds/zundamon-unchi.wav");
});

test("鳴らさない: 何も作らない (AudioContext がないときも)", async () => {
  const ctx = new FakeContext();
  await playAlert(ctx, "off");
  await playAlert(null, "siren");
  assert.equal(ctx.oscillators.length + ctx.sources.length, 0);
});

test("サイレン: 1 つの音を約 3.6 秒、低い音と高い音の間で 3 往復させる", async () => {
  const ctx = new FakeContext();
  await playAlert(ctx, "siren");
  assert.equal(ctx.oscillators.length, 1);
  const [osc] = ctx.oscillators;
  assert.equal(osc.type, "sawtooth");
  const highs = osc.frequency.events.filter(([, v]) => v === 1300);
  assert.equal(highs.length, 3);
  assert.ok(Math.abs(osc.stopAt - osc.startAt - 3.61) < 1e-9);
});

test("目覚まし: ピピピピッを 3 回 (12 音)、ピピッは 3 音", async () => {
  const alarm = new FakeContext();
  await playAlert(alarm, "alarm");
  assert.equal(alarm.oscillators.length, 12);
  assert.ok(alarm.oscillators.every((o) => o.type === "square"));
  const beep = new FakeContext();
  await playAlert(beep, "beep");
  assert.equal(beep.oscillators.length, 3);
});

test("ずんだもん: 音声ファイルを 1 回だけ取ってきて、鳴らすたびに再生する", async () => {
  const fetched = [];
  globalThis.fetch = async (url) => {
    fetched.push(url);
    return { ok: true, arrayBuffer: async () => new ArrayBuffer(8) };
  };
  const ctx = new FakeContext();
  await playAlert(ctx, "zundamon_nanoda");
  await playAlert(ctx, "zundamon_nanoda");
  assert.deepEqual(fetched, ["sounds/zundamon-unchi-nanoda.wav"]);
  assert.equal(ctx.decoded, 1);
  assert.equal(ctx.sources.length, 2);
  assert.ok(ctx.sources.every((s) => s.buffer && s.to === ctx.destination && s.startAt >= ctx.currentTime));
});

test("ずんだもん: 取ってこられなければエラーにし、次はやり直す", async () => {
  let calls = 0;
  globalThis.fetch = async () => {
    calls++;
    return calls === 1 ? { ok: false, status: 404 } : { ok: true, arrayBuffer: async () => new ArrayBuffer(8) };
  };
  const ctx = new FakeContext();
  await assert.rejects(playAlert(ctx, "zundamon"), /音声を取得できません \(404\)/);
  await playAlert(ctx, "zundamon");
  assert.equal(calls, 2);
  assert.equal(ctx.sources.length, 1);
});

test("鳴らした音の長さを返す (鳴らし続けるときの間隔に使う)", async () => {
  const lengths = {};
  for (const id of ["siren", "alarm", "beep", "off"]) lengths[id] = (await playAlert(new FakeContext(), id)).duration;
  assert.deepEqual(lengths, { siren: 3.6, alarm: 2.17, beep: 0.64, off: 0 });
  assert.equal((await playAlert(null, "siren")).duration, 0);
  globalThis.fetch = async () => ({ ok: true, arrayBuffer: async () => new ArrayBuffer(8) });
  assert.equal((await playAlert(new FakeContext(), "zundamon")).duration, 0.81); // 音声ファイルの長さ
});

test("stop(): 鳴っている途中の音と、まだ鳴っていない音をすぐ止める", async () => {
  const ctx = new FakeContext();
  const sound = await playAlert(ctx, "alarm");
  sound.stop();
  assert.equal(ctx.oscillators.length, 12);
  assert.ok(ctx.oscillators.every((o) => o.stoppedNow));
  globalThis.fetch = async () => ({ ok: true, arrayBuffer: async () => new ArrayBuffer(8) });
  const voice = await playAlert(ctx, "zundamon");
  voice.stop();
  assert.ok(ctx.sources.at(-1).stoppedNow);
  // 止め終わった音をもう一度止めても (古いブラウザが例外を出しても)、エラーにしない
  ctx.oscillators[0].stop = () => { throw new Error("InvalidStateError"); };
  sound.stop();
  (await playAlert(ctx, "off")).stop();
});
