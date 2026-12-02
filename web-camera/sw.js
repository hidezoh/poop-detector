// Service Worker: アプリの画面 (静的ファイル) と、ブラウザ内検出のモデルをキャッシュする (オフラインで開くため)。
// 検出 API (/api, /ws) は常にネットワークへ。静的ファイルを変えたら VERSION を上げる。
const VERSION = "v24";
const CACHE = `poop-camera-${VERSION}`;
const SHELL = [
  "./",
  "index.html",
  "app.js",
  "alarm.js",
  "detector.js",
  "format.js",
  "geometry.js",
  "relay.js",
  "settings.js",
  "sounds.js",
  "sounds/zundamon-unchi.wav",
  "sounds/zundamon-unchi-nanoda.wav",
  "style.css",
  "manifest.webmanifest",
  "icons/icon.svg",
  "icons/icon-192.png",
  "icons/icon-512.png",
];

/**
 * ブラウザ内検出のモデル (約 12MB)。版ごとに URL が変わる (vendor/models/<名前>-v<版>.onnx。#40) ので、
 * キャッシュには、最後に取得した 1 つの版だけを残す。以前の置き場所 (vendor/model.onnx) も同じに扱う。
 */
const isModel = (url) => {
  const path = new URL(url).pathname;
  return path.includes("/vendor/models/") || path.endsWith("/vendor/model.onnx");
};
const isModelInfo = (url) => new URL(url).pathname.endsWith("/vendor/model.json");
/** モデルと同じ場所の vendor/model.json。 */
const infoUrlOf = (modelUrl) => {
  const u = new URL(modelUrl);
  return `${u.origin}${u.pathname.slice(0, u.pathname.indexOf("/vendor/"))}/vendor/model.json`;
};
/**
 * 取得したが、指すモデルをまだキャッシュできていない model.json の置き場所。オフラインで開いたときに使う
 * model.json は、モデルと組みで使えるものだけにする (新しい版のモデルを取得できなかったら、前の組み合わせを残す)。
 */
const pendingKey = (infoUrl) => `${infoUrl.split("?")[0]}?pending`;

/** model.json が指すモデルの URL (url のない古い model.json は model.onnx)。読めなければ null。 */
async function modelOf(infoResponse, infoUrl) {
  try {
    const info = await infoResponse.clone().json();
    return new URL(typeof info?.url === "string" && info.url ? info.url : "model.onnx", infoUrl).href;
  } catch {
    return null;
  }
}

/** keep (URL。null は飛ばす) のほかのモデルを消す。 */
async function pruneModels(cache, ...keep) {
  for (const old of await cache.keys()) {
    if (isModel(old.url) && !keep.includes(old.url)) await cache.delete(old);
  }
}

/** model.json を、モデルと組みで使えるものとして残し、ほかの版のモデルを消す (1 版ごとに約 12MB 増えないように)。 */
async function commitModelInfo(cache, infoUrl, infoResponse, modelUrl) {
  await cache.put(infoUrl, infoResponse);
  await cache.delete(pendingKey(infoUrl));
  await pruneModels(cache, modelUrl);
}

/** 取得した応答をキャッシュに入れる (model.json とモデルは、組み合わせがずれないように)。 */
async function store(request, response) {
  const cache = await caches.open(CACHE);
  if (isModelInfo(request.url)) {
    const model = await modelOf(response, request.url);
    if (model && (await cache.match(model))) await commitModelInfo(cache, request.url, response, model);
    else await cache.put(pendingKey(request.url), response); // モデルを取得できるまで、前の組み合わせを残す
    return;
  }
  await cache.put(request, response);
  if (!isModel(request.url)) return;
  const infoUrl = infoUrlOf(request.url);
  const pending = await cache.match(pendingKey(infoUrl));
  if (pending && (await modelOf(pending, infoUrl)) === request.url) {
    await commitModelInfo(cache, infoUrl, pending, request.url);
    return;
  }
  // 待っている model.json が指していないモデル: 今の組み合わせのモデルと、このモデルだけを残す
  const committed = await cache.match(infoUrl);
  await pruneModels(cache, request.url, committed ? await modelOf(committed, infoUrl) : null);
}

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))),
    ),
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.pathname.includes("/api/") || url.pathname.includes("/ws/")) {
    return; // ブラウザに任せる (キャッシュしない)
  }
  // ネットワーク優先、オフライン時だけキャッシュ (更新がすぐ反映されるように)。
  // エラーの応答 (404 など) はキャッシュに入れない (オフラインのときに、前の正しいファイルを返すため)
  event.respondWith(
    fetch(event.request)
      .then((res) => {
        if (res.ok) {
          const saving = store(event.request, res.clone()).catch(() => {});
          // 保存し終えるまで Service Worker を止めない。延ばせなくても (例外)、応答は返す
          try {
            event.waitUntil(saving);
          } catch { /* 保存は続く */ }
        }
        return res;
      })
      .catch(() => caches.match(event.request)),
  );
});
