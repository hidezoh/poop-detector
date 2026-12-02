// web-camera/sw.js (Service Worker) のテスト。sw.js をそのまま Node の vm で動かし、
// caches と fetch は偽物にする (ブラウザがなくても、キャッシュに残るものを確かめられる)。
// 実行: node --test tests/web/sw.test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const SW = readFileSync(new URL("../../web-camera/sw.js", import.meta.url), "utf8");
const SCOPE = "https://poop.example/cam/";
const INFO = `${SCOPE}vendor/model.json`;
const V1 = `${SCOPE}vendor/models/poop-overhead-v1.onnx`;
const V2 = `${SCOPE}vendor/models/poop-overhead-v2.onnx`;

/** Cache API の偽物 (URL で引く)。 */
class FakeCache {
  constructor() { this.entries = new Map(); }
  async put(req, res) { this.entries.set(keyOf(req), res.clone()); }
  async match(req) { return this.entries.get(keyOf(req))?.clone(); }
  async delete(req) { return this.entries.delete(keyOf(req)); }
  async keys() { return [...this.entries.keys()].map((u) => new Request(u)); }
  async addAll() {}
}
const keyOf = (req) => (typeof req === "string" ? req : req.url);

/** sw.js を読み込んだ Service Worker。net: URL → 応答 (なければ通信できない)。 */
function loadSw() {
  const handlers = {};
  const stores = new Map();
  const caches = {
    async open(name) {
      if (!stores.has(name)) stores.set(name, new FakeCache());
      return stores.get(name);
    },
    async keys() { return [...stores.keys()]; },
    async delete(name) { return stores.delete(name); },
    async match(req) {
      for (const c of stores.values()) {
        const r = await c.match(req);
        if (r) return r;
      }
      return undefined;
    },
  };
  const sw = {
    net: new Map(),
    caches,
    dispatch: (event) => handlers.fetch(event),
    async fetchOnce(url, init = {}) {
      const waits = [];
      let responded = null;
      const event = {
        request: new Request(url, init),
        respondWith(p) { responded = p; },
        waitUntil(p) { waits.push(p); },
      };
      handlers.fetch(event);
      const res = await responded;
      await Promise.all(waits);
      await new Promise((r) => setTimeout(r, 0)); // 保存の続き (then の中) を待つ
      await Promise.all(waits);
      return res;
    },
    /** キャッシュにある URL (並べ替えて)。 */
    async cached() {
      const urls = [];
      for (const c of stores.values()) urls.push(...(await c.keys()).map((r) => r.url));
      return urls.sort();
    },
  };
  const fetch = async (req) => {
    const r = sw.net.get(new URL(req.url).href.split("?")[0]);
    if (!r) throw new TypeError("Failed to fetch");
    return r();
  };
  const context = {
    self: { addEventListener: (type, h) => { handlers[type] = h; }, skipWaiting() {}, clients: { claim() {} } },
    caches, fetch, URL, Request, Response, console, setTimeout,
  };
  vm.runInNewContext(SW, context);
  return sw;
}

const json = (data) => () => new Response(JSON.stringify(data), { status: 200 });
const bytes = (text) => () => new Response(text, { status: 200 });
const notFound = () => new Response("Not Found", { status: 404 });
const info = (version) => ({ version, url: `models/poop-overhead-v${version}.onnx` });

/** v1 の model.json とモデルを取得して、キャッシュに入った状態にする。 */
async function withV1() {
  const sw = loadSw();
  sw.net.set(INFO, json(info(1)));
  sw.net.set(V1, bytes("model-v1"));
  await sw.fetchOnce(INFO, { cache: "no-store" });
  await sw.fetchOnce(V1);
  return sw;
}

test("sw: model.json とモデルを取得したら、オフラインでもその組み合わせを返す", async () => {
  const sw = await withV1();
  assert.deepEqual(await sw.cached(), [INFO, V1]);
  sw.net.clear(); // オフライン
  assert.equal((await (await sw.fetchOnce(INFO)).json()).version, 1);
  assert.equal(await (await sw.fetchOnce(V1)).text(), "model-v1");
});

test("sw: 新しい版のモデルを取得したら、前の版のモデルを消す (1 版だけ残す)", async () => {
  const sw = await withV1();
  sw.net.set(INFO, json(info(2)));
  sw.net.set(V2, bytes("model-v2"));
  await sw.fetchOnce(INFO, { cache: "no-store" });
  await sw.fetchOnce(V2);
  assert.deepEqual(await sw.cached(), [INFO, V2]);
  sw.net.clear();
  assert.equal((await (await sw.fetchOnce(INFO)).json()).version, 2);
});

test("sw: 新しい版のモデルを取得できなかったら、オフライン用には前の組み合わせを残す", async () => {
  const sw = await withV1();
  sw.net.set(INFO, json(info(2)));
  sw.net.set(V2, notFound); // まだ置かれていない・通信が切れた
  const res = await sw.fetchOnce(INFO, { cache: "no-store" });
  assert.equal((await res.json()).version, 2); // ページには新しい model.json を返す (新しい版を試す)
  assert.equal((await sw.fetchOnce(V2)).status, 404);
  // オフラインで開き直すと、最後に使えた組み合わせ (v1) で見張れる
  sw.net.clear();
  assert.equal((await (await sw.fetchOnce(INFO)).json()).version, 1);
  assert.equal(await (await sw.fetchOnce(V1)).text(), "model-v1");
});

test("sw: 前の組み合わせを残したあとでも、新しい版のモデルを取得できたら、新しい組み合わせにする", async () => {
  const sw = await withV1();
  sw.net.set(INFO, json(info(2)));
  sw.net.set(V2, notFound);
  await sw.fetchOnce(INFO, { cache: "no-store" });
  await sw.fetchOnce(V2);
  sw.net.set(V2, bytes("model-v2")); // 次に確かめたときは取得できた (model.json は取り直さない)
  await sw.fetchOnce(V2);
  assert.deepEqual(await sw.cached(), [INFO, V2]);
  sw.net.clear();
  assert.equal((await (await sw.fetchOnce(INFO)).json()).version, 2);
  assert.equal(await (await sw.fetchOnce(V2)).text(), "model-v2");
});

test("sw: エラーの応答はキャッシュに入れない。api/ はブラウザに任せる", async () => {
  const sw = loadSw();
  sw.net.set(`${SCOPE}index.html`, () => new Response("oops", { status: 500 }));
  assert.equal((await sw.fetchOnce(`${SCOPE}index.html`)).status, 500);
  assert.deepEqual(await sw.cached(), []);
  let responded = false;
  sw.dispatch({
    request: new Request(`${SCOPE}api/model/local-0123456789abcdef.onnx`),
    respondWith() { responded = true; },
    waitUntil() {},
  });
  assert.equal(responded, false);
});
