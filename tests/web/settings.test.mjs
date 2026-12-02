// web-camera/settings.js のテスト。localStorage・location・history は偽物に差し替える。
// 実行: node --test tests/web/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import {
  DEFAULTS, STORAGE_KEY, loadSettings, parseMaxSide, parsePlace, parseSound, parseSource, parseTiles, parseTransport,
  saveSettings, settingsFromForm, tileOptions,
} from "../../web-camera/settings.js";

/** localStorage の偽物。getItem / setItem を投げるようにもできる (プライベートモードなど)。 */
function fakeStorage(initial = {}, { failGet = false, failSet = false } = {}) {
  const data = new Map(Object.entries(initial));
  return {
    data,
    getItem(k) { if (failGet) throw new Error("SecurityError"); return data.has(k) ? data.get(k) : null; },
    setItem(k, v) { if (failSet) throw new Error("QuotaExceededError"); data.set(k, String(v)); },
  };
}

/** location と history の偽物。replaceState で URL から # 以降が消えたかを見る。 */
function fakeUrl(hash = "") {
  const location = { hash, pathname: "/", search: "" };
  const replaced = [];
  const history = { replaceState: (_s, _t, url) => { replaced.push(url); location.hash = ""; } };
  return { location, history, replaced };
}

const load = (stored, hash = "", opts = {}) => {
  const storage = fakeStorage(stored === undefined ? {} : { [STORAGE_KEY]: JSON.stringify(stored) }, opts);
  const { location, history, replaced } = fakeUrl(hash);
  return { s: loadSettings({ storage, location, history }), storage, replaced };
};

test("保存がなければ既定値", () => {
  const { s, replaced, storage } = load(undefined);
  assert.deepEqual(s, DEFAULTS);
  assert.deepEqual(replaced, []);
  assert.equal(storage.data.size, 0); // 読むだけでは保存しない
});

test("以前の既定 960 と、選べない値は直す (960 は「自動」、タイルと音は既定)", () => {
  const { s } = load({ maxSide: 960, tiles: "9x9", sound: "bogus", interval: 1, cameraId: "garden" });
  assert.equal(s.maxSide, "auto");
  assert.equal(s.tiles, "4x2");
  assert.equal(s.sound, "zundamon");
  assert.equal(s.interval, 1);
  assert.equal(s.cameraId, "garden");
});

test("以前の既定のまま保存された「なし」(1x1) は、今の既定 (4x2) にする。今の「なし」はそのまま", () => {
  assert.equal(load({ tiles: "1x1" }).s.tiles, "4x2");
  assert.equal(load({ tiles: "none" }).s.tiles, "none");
});

test("選べる値はそのまま (文字列で保存されていても、長辺は数に戻す)", () => {
  const { s } = load({ maxSide: "1920", tiles: "4x2", sound: "alarm" });
  assert.equal(s.maxSide, 1920);
  assert.equal(s.tiles, "4x2");
  assert.equal(s.sound, "alarm");
});

test("以前の「このブラウザの中で検出」(transport: browser) は、見張る場所の「このスマホ」にする", () => {
  const { s } = load({ transport: "browser" });
  assert.equal(s.place, "phone");
  assert.equal(s.transport, "ws"); // サーバーに戻したときの通信は既定
  // 以前の WebSocket / HTTP は、見張る場所が「サーバー」で、通信はそのまま
  assert.deepEqual([load({ transport: "http" }).s.place, load({ transport: "http" }).s.transport], ["server", "http"]);
  // 今の書き方で保存したものは、そのまま
  assert.equal(load({ place: "phone", transport: "http" }).s.transport, "http");
  assert.equal(load({ place: "server", transport: "browser" }).s.place, "server");
});

test("映像: 既定は「このスマホのカメラ」。「サーバーにつないだカメラ」を覚え、選べない値は既定にする", () => {
  assert.equal(load(undefined).s.source, "camera");
  assert.equal(load({ source: "server" }).s.source, "server");
  assert.equal(load({ source: "rtsp" }).s.source, "camera");
  // #44 より前に保存した設定 (source がない) は、このスマホのカメラのまま
  assert.equal(load({ place: "phone", transport: "http" }).s.source, "camera");
});

test("「詳しく」を開いているかを覚える (true のときだけ開く)", () => {
  assert.equal(load({ showDetails: true }).s.showDetails, true);
  assert.equal(load({ showDetails: "yes" }).s.showDetails, false);
  assert.equal(load(undefined).s.showDetails, false);
});

test("壊れた保存・読めない localStorage (プライベートモードなど) は既定値", () => {
  const broken = fakeStorage({ [STORAGE_KEY]: "{not json" });
  const { location, history } = fakeUrl();
  assert.deepEqual(loadSettings({ storage: broken, location, history }), DEFAULTS);
  assert.deepEqual(load({ cameraId: "x" }, "", { failGet: true }).s, DEFAULTS);
});

test("#token=…&camera=… で開くと、保存して URL から消す", () => {
  const { s, storage, replaced } = load({ maxSide: 960 }, "#token=abc123&camera=garden");
  assert.equal(s.token, "abc123");
  assert.equal(s.cameraId, "garden");
  assert.deepEqual(replaced, ["/"]);
  const saved = JSON.parse(storage.data.get(STORAGE_KEY));
  assert.equal(saved.token, "abc123");
  assert.equal(saved.maxSide, "auto"); // 直した値で保存する
});

test("# に token も camera もなければ、URL も保存も触らない", () => {
  const { replaced, storage } = load({ cameraId: "x" }, "#other=1");
  assert.deepEqual(replaced, []);
  assert.equal(JSON.parse(storage.data.get(STORAGE_KEY)).cameraId, "x"); // 元のまま
});

test("保存できなくても例外にしない", () => {
  assert.doesNotThrow(() => saveSettings({ a: 1 }, fakeStorage({}, { failSet: true })));
  assert.doesNotThrow(() => load(undefined, "#token=t", { failSet: true }));
});

test("値の正規化", () => {
  assert.deepEqual([640, "1280", 3840, 960, "auto", "x"].map(parseMaxSide), [640, 1280, 3840, "auto", "auto", "auto"]);
  assert.deepEqual(["none", "3x2", "4x3", "5x5", undefined].map(parseTiles), ["none", "3x2", "4x3", "4x2", "4x2"]);
  assert.deepEqual(["siren", "off", "nope"].map(parseSound), ["siren", "off", "zundamon"]);
  assert.deepEqual(["server", "phone", "browser", undefined].map(parsePlace), ["server", "phone", "server", "server"]);
  assert.deepEqual(["ws", "http", "browser", undefined].map(parseTransport), ["ws", "http", "ws", "ws"]);
  assert.deepEqual(["camera", "server", "phone", undefined].map(parseSource), ["camera", "server", "camera", "camera"]);
  assert.deepEqual(tileOptions("4x2"), { cols: 4, rows: 2, overlap: 0.2, full: true }); // 分けるときは全体も見る
  assert.deepEqual(tileOptions("none"), { cols: 1, rows: 1, overlap: 0.2, full: false });
});

test("設定の画面の入力から、保存する設定を作る", () => {
  const form = (v) => Object.fromEntries(Object.entries(v).map(([k, x]) => [k, { value: x }]));
  const base = {
    cameraId: " garden ", interval: "2", source: "server", place: "phone", transport: "http", backend: "wasm",
    tiles: "4x2", maxSide: "1920", facing: "user", sound: "siren", token: " tok ",
  };
  assert.deepEqual(settingsFromForm(form(base)), {
    cameraId: "garden", interval: 2, source: "server", place: "phone", transport: "http", backend: "wasm",
    tiles: "4x2", maxSide: 1920, facing: "user", sound: "siren", token: "tok", showDetails: false,
  });
  // 設定の画面にない値 (「詳しく」を開いているか) は、今の設定から引き継ぐ
  assert.equal(settingsFromForm(form(base), { ...DEFAULTS, showDetails: true }).showDetails, true);
  // 空のカメラ名・送信間隔、1 未満の間隔、選べない値
  const odd = settingsFromForm(form({
    ...base, cameraId: "  ", interval: "", source: "x", place: "x", transport: "browser", tiles: "9x9", maxSide: "auto",
    sound: "x",
  }));
  assert.equal(odd.source, "camera");
  assert.equal(odd.place, "server");
  assert.equal(odd.transport, "ws");
  assert.equal(odd.cameraId, "phone");
  assert.equal(odd.interval, 3);
  assert.equal(odd.tiles, "4x2");
  assert.equal(odd.maxSide, "auto");
  assert.equal(odd.sound, "zundamon");
  assert.equal(settingsFromForm(form({ ...base, interval: "0.5" })).interval, 1);
});
