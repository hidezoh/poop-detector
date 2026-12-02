// web-camera/relay.js のテスト (サーバーにつないだカメラのコマを受け取る。#44)。
// fetch と画像の読み込みは偽物に差し替え、サーバー (poopcam-server の /api/cameras・/api/frame) の応答を作る。
// 実行: node --test tests/web/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import {
  CAMERAS_PATH, FRAME_PATH, FrameError, STARTING_LIMIT_SEC, authHeaders, fetchCameras, fetchFrame, frameErrorKind,
  framePath, isSameFrame, parseSeq, waitedKind,
} from "../../web-camera/relay.js";

/** fetch の偽物。呼ばれた URL と設定を calls に残し、reply (Response か、投げる Error) を返す。 */
function fakeFetch(reply) {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, init });
    const r = typeof reply === "function" ? reply(url, init) : reply;
    if (r instanceof Error) throw r;
    return r;
  };
  return { fetchImpl, calls };
}

const json = (body, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { "Content-Type": "application/json" },
});

/** api/frame の 200 の応答。本文を最後まで読んだか・途中でやめたかを stream で見る。seq・age が null ならヘッダーなし。 */
function jpegResponse({ seq, age = "0.05", type = "image/jpeg", bytes = [0xff, 0xd8, 0xff, 0xd9] } = {}) {
  const stream = { read: false, canceled: false };
  const body = new ReadableStream({
    pull(c) {
      stream.read = true;
      c.enqueue(new Uint8Array(bytes));
      c.close();
    },
    cancel() { stream.canceled = true; },
  });
  const headers = { "Content-Type": type, "Cache-Control": "no-store" };
  if (seq !== null) headers["X-Frame-Seq"] = String(seq);
  if (age !== null) headers["X-Frame-Age"] = age;
  return { res: new Response(body, { status: 200, headers }), stream };
}

/** decodeImage の偽物。受け取った Blob を残し、決まった大きさの画像を返す。 */
function fakeDecode({ fail = false } = {}) {
  const blobs = [];
  const decode = async (blob) => {
    blobs.push(blob);
    if (fail) throw new Error("InvalidStateError");
    let closed = false;
    return { image: "bitmap", width: 3840, height: 2160, close() { closed = true; }, get closed() { return closed; } };
  };
  return { decode, blobs };
}

test("parseSeq: X-Frame-Seq を数にする (ない・数でない・負・小数・指数は null)", () => {
  assert.deepEqual(["12", "0", " 7 ", null, undefined, "", "abc", "-1", "1.5", "1e3", "99999999999999999999"].map(parseSeq),
    [12, 0, 7, null, null, null, null, null, null, null, null]);
});

test("isSameFrame: 番号が同じときだけ同じ (番号が分からなければ検出する)", () => {
  assert.equal(isSameFrame(5, 5), true);
  assert.equal(isSameFrame(6, 5), false);
  assert.equal(isSameFrame(1, 25), false); // サーバーを起動し直すと番号が戻る。同じでなければ検出する
  assert.equal(isSameFrame(null, null), false);
  assert.equal(isSameFrame(5, null), false); // 監視を始めて最初のコマ
});

test("framePath: 同じ場所の api/ の下だけ (トークンを付けて取りに行くので、ほかのサイトに送らない)", () => {
  assert.equal(framePath({ frame_path: "api/frame" }), "api/frame");
  assert.equal(framePath({ frame_path: "api/frame/garden" }), "api/frame/garden");
  for (const bad of ["https://example.com/api/frame", "//example.com/api/frame", "/api/frame", "api/../x",
    "api//frame", "api/frame?x=1", "ws/detect", "", 3, null]) {
    assert.equal(framePath({ frame_path: bad }), FRAME_PATH, String(bad));
  }
  assert.equal(framePath(undefined), FRAME_PATH);
});

test("authHeaders: トークンは Authorization ヘッダーで送る (なければ付けない)", () => {
  assert.deepEqual(authHeaders("abc"), { Authorization: "Bearer abc" });
  assert.deepEqual(authHeaders(""), {});
});

test("fetchCameras: カメラがあれば ok。トークンはヘッダーで送り、URL に入れない", async () => {
  const cameras = [{ id: "server", label: "サーバーにつないだカメラ", frame_path: "api/frame" }];
  const { fetchImpl, calls } = fakeFetch(json({ cameras }));
  const check = await fetchCameras("secret", { fetchImpl });
  assert.equal(check.status, "ok");
  assert.deepEqual(check.cameras, cameras);
  assert.equal(check.detail, "つながっています (サーバーにつないだカメラ 1 台)");
  assert.equal(calls[0].url, CAMERAS_PATH);
  assert.deepEqual(calls[0].init.headers, { Authorization: "Bearer secret" });
  assert.equal(calls[0].init.cache, "no-store");
  assert.doesNotMatch(calls[0].url, /secret/);
});

test("fetchCameras: 選べない理由 (カメラなし・トークン・サーバーなし・つながらない)", async () => {
  const cases = [
    [json({ cameras: [] }), "x", "none"],
    [json({ detail: "トークンが違います" }, 401), "", "token"],
    [json({ detail: "トークンが違います" }, 401), "wrong", "badToken"],
    [new Response("Not Found", { status: 404 }), "x", "noserver"], // 公開版 (静的ホスティング)
    [new Response("<!doctype html>", { status: 200, headers: { "Content-Type": "text/html" } }), "x", "noserver"],
    [new Response("Bad Gateway", { status: 502 }), "x", "down"], // Cloudflare Tunnel の先のサーバーが止まっている
    [new TypeError("Failed to fetch"), "x", "down"],
  ];
  for (const [reply, token, status] of cases) {
    const { fetchImpl } = fakeFetch(reply);
    const check = await fetchCameras(token, { fetchImpl });
    assert.equal(check.status, status, `${status}: ${check.detail}`);
    assert.deepEqual(check.cameras, []);
    assert.ok(check.detail);
  }
  const { fetchImpl } = fakeFetch(new TypeError("Failed to fetch"));
  assert.equal((await fetchCameras("x", { fetchImpl })).detail, "つながりません (api/cameras: Failed to fetch)");
});

test("fetchFrame: 新しいコマは読み込んで、番号と届いてからの秒数を返す", async () => {
  const { res, stream } = jpegResponse({ seq: 42, age: "0.25" });
  const { fetchImpl, calls } = fakeFetch(res);
  const { decode, blobs } = fakeDecode();
  const got = await fetchFrame("api/frame", { token: "secret", lastSeq: 41, fetchImpl, decode });
  assert.equal(got.same, false);
  assert.equal(got.seq, 42);
  assert.equal(got.age, 0.25);
  assert.deepEqual([got.frame.width, got.frame.height], [3840, 2160]);
  assert.equal(stream.read, true);
  assert.equal(blobs.length, 1);
  assert.equal(blobs[0].type, "image/jpeg");
  assert.equal(blobs[0].size, 4);
  assert.equal(calls[0].url, "api/frame");
  assert.deepEqual(calls[0].init.headers, { Authorization: "Bearer secret" });
  assert.equal(calls[0].init.cache, "no-store");
});

test("fetchFrame: 前と同じ番号のコマは、本文を読まずにやめ、読み込まない (検出し直さない)", async () => {
  const { res, stream } = jpegResponse({ seq: 7 });
  const { fetchImpl } = fakeFetch(res);
  const { decode, blobs } = fakeDecode();
  const got = await fetchFrame("api/frame", { token: "", lastSeq: 7, fetchImpl, decode });
  assert.deepEqual(got, { seq: 7, age: 0.05, same: true });
  assert.equal(stream.canceled, true);
  assert.equal(blobs.length, 0);
});

test("fetchFrame: 番号のヘッダーがなければ、毎回新しいコマとして検出する", async () => {
  const { decode, blobs } = fakeDecode();
  for (let i = 0; i < 2; i += 1) {
    const { res } = jpegResponse({ seq: null, age: null });
    const { fetchImpl } = fakeFetch(res);
    const got = await fetchFrame("api/frame", { lastSeq: null, fetchImpl, decode });
    assert.equal(got.same, false);
    assert.equal(got.seq, null);
    assert.equal(got.age, null);
  }
  assert.equal(blobs.length, 2);
});

test("fetchFrame: 受け取れないときは、種類と、サーバーの説明を FrameError で返す", async () => {
  const cases = [
    [json({ detail: "カメラの映像がまだ届いていません (つないでいるところです)", reason: "starting" }, 503), "starting",
      "api/frame が 503: カメラの映像がまだ届いていません (つないでいるところです)"],
    [json({ detail: "カメラの映像が 20 秒届いていません (カメラにつながっていません)", reason: "stale" }, 503), "stale",
      "api/frame が 503: カメラの映像が 20 秒届いていません (カメラにつながっていません)"],
    [new Response("Service Unavailable", { status: 503 }), "lost", "api/frame が 503"], // JSON でない (途中の機器)
    [json({ detail: "トークンが違います" }, 401), "token", "api/frame が 401: トークンが違います"],
    [json({ detail: "サーバーにつないだカメラがありません (RTSP_URL が未設定)" }, 404), "none",
      "api/frame が 404: サーバーにつないだカメラがありません (RTSP_URL が未設定)"],
    [new TypeError("Failed to fetch"), "lost", "api/frame: Failed to fetch"],
  ];
  for (const [reply, kind, detail] of cases) {
    const { fetchImpl } = fakeFetch(reply);
    const { decode, blobs } = fakeDecode();
    await assert.rejects(fetchFrame("api/frame", { token: "x", fetchImpl, decode }), (e) => {
      assert.ok(e instanceof FrameError);
      assert.equal(e.kind, kind);
      assert.equal(e.detail, detail);
      return true;
    });
    assert.equal(blobs.length, 0);
  }
});

test("fetchFrame: 画像でない応答・読み込めない画像は decode", async () => {
  const html = jpegResponse({ seq: 1, type: "text/html" }).res;
  const { decode } = fakeDecode();
  await assert.rejects(fetchFrame("api/frame", { fetchImpl: fakeFetch(html).fetchImpl, decode }),
    (e) => e.kind === "decode" && /画像ではありません \(text\/html\)/.test(e.detail));
  const broken = jpegResponse({ seq: 2 }).res;
  await assert.rejects(fetchFrame("api/frame", { fetchImpl: fakeFetch(broken).fetchImpl, decode: fakeDecode({ fail: true }).decode }),
    (e) => e.kind === "decode" && /読み込めません: InvalidStateError/.test(e.detail));
});

test("frameErrorKind: 503 の理由 (starting / stale) だけ見分け、ほかの失敗はつながらないとみなす", () => {
  assert.equal(frameErrorKind(503, "starting"), "starting");
  assert.equal(frameErrorKind(503, "stale"), "stale");
  assert.equal(frameErrorKind(503, undefined), "lost");
  assert.equal(frameErrorKind(503, "other"), "lost");
  assert.equal(frameErrorKind(401), "token");
  assert.equal(frameErrorKind(404), "none");
  assert.equal(frameErrorKind(500), "lost");
  assert.equal(frameErrorKind(530), "lost");
});

test("waitedKind: カメラにつないでいるところが長く続いたら、映像が届かない (カメラの電源・URL を確かめてもらう)", () => {
  assert.equal(STARTING_LIMIT_SEC, 20);
  assert.equal(waitedKind("starting", 0), "starting");
  assert.equal(waitedKind("starting", 19.9), "starting");
  assert.equal(waitedKind("starting", 20), "stale");
  // ほかの種類は、待った時間で変えない
  assert.equal(waitedKind("lost", 60), "lost");
  assert.equal(waitedKind("stale", 0), "stale");
});
