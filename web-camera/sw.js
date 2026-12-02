// Service Worker: アプリの画面 (静的ファイル) だけをキャッシュする。
// 検出 API (/api, /ws) は常にネットワークへ。静的ファイルを変えたら VERSION を上げる。
const VERSION = "v23";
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
  // ネットワーク優先、オフライン時だけキャッシュ (更新がすぐ反映されるように)
  event.respondWith(
    fetch(event.request)
      .then((res) => {
        const copy = res.clone();
        caches.open(CACHE).then((c) => c.put(event.request, copy));
        return res;
      })
      .catch(() => caches.match(event.request)),
  );
});
