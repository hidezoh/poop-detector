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

/** 取得した応答をキャッシュに入れる。モデルなら、ほかの版のモデルを消す (1 版ごとに約 12MB 増えないように)。 */
async function store(request, response) {
  const cache = await caches.open(CACHE);
  await cache.put(request, response);
  if (!isModel(request.url)) return;
  for (const old of await cache.keys()) {
    if (old.url !== request.url && isModel(old.url)) await cache.delete(old);
  }
}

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
        if (res.ok) event.waitUntil(store(event.request, res.clone()).catch(() => {}));
        return res;
      })
      .catch(() => caches.match(event.request)),
  );
});
