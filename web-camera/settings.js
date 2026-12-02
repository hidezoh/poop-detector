// PWA の設定 (端末の localStorage に保存する)。値の正規化と、読み込み・保存をまとめる。
// 読み込んだだけでは、画面の部品にもストレージにも触らない (Node のテストで読み込めるように)。

import { ALERT_SOUNDS } from "./sounds.js";

export const STORAGE_KEY = "poop-camera-settings";
export const DEFAULTS = {
  cameraId: "phone", interval: 3, source: "camera", place: "server", transport: "ws", backend: "auto", tiles: "4x2",
  maxSide: "auto", facing: "environment", sound: "zundamon", token: "", showDetails: false,
};
// 映像: このスマホのカメラ / サーバーにつないだカメラ (Tapo など。#44)。
// サーバーにつないだカメラは、サーバーから 1 コマずつ受け取り、このスマホの中で検出する (見張る場所は使わない)
export const SOURCES = ["camera", "server"];
// 見張る場所: サーバー (LINE などにも通知) / このスマホ (ブラウザの中で検出。サーバー不要)。
// サーバーとの通信 (WebSocket / HTTP) は「詳しい設定」で選ぶ。
// 以前は「送信方法」の 1 つ (transport の "browser") が「このスマホ」だった
export const PLACES = ["server", "phone"];
export const TRANSPORTS = ["ws", "http"];
// 「送信画像の長辺」で選べる大きさ (ほかは「自動」)
export const MAX_SIDES = [640, 1280, 1920, 3840];
// ブラウザ内検出のタイル分割で選べる「列x行」と「なし」。サーバーの DETECT_TILE_COLS / ROWS と同じ意味。
// 分けるときは、画像全体も 1 回見る (サーバーの DETECT_TILE_FULL=true と同じ)。
// 既定の 4x2 は、高い所に置いたカメラの映像 (4K・縮めた録画・画面写真) で小さなフンが見つかる分け方。
// 「なし」は以前 "1x1" だった。以前の既定のまま保存された "1x1" は、選び直したのか区別できないので、
// 今の既定 (4x2) にする
export const TILE_LAYOUTS = ["none", "2x2", "3x2", "4x2", "4x3"];
const TILE_OVERLAP = 0.2; // サーバーの既定 (DETECT_TILE_OVERLAP=0.2) と同じ

export const parseSound = (v) => (ALERT_SOUNDS.includes(v) ? v : DEFAULTS.sound);
export const parseTiles = (v) => (TILE_LAYOUTS.includes(v) ? v : DEFAULTS.tiles);
export const parsePlace = (v) => (PLACES.includes(v) ? v : DEFAULTS.place);
export const parseSource = (v) => (SOURCES.includes(v) ? v : DEFAULTS.source);
export const parseTransport = (v) => (TRANSPORTS.includes(v) ? v : DEFAULTS.transport);

/** 「送信画像の長辺」の値 (数か文字列) を、選べる大きさの数か "auto" にする。 */
export function parseMaxSide(v) {
  const n = Number(v);
  return MAX_SIDES.includes(n) ? n : "auto";
}

/** ブラウザ内検出に渡すタイルの分け方。分けるときは、画像全体も 1 回見る (full)。 */
export function tileOptions(tiles) {
  if (tiles === "none") return { cols: 1, rows: 1, overlap: TILE_OVERLAP, full: false };
  const [cols, rows] = tiles.split("x").map(Number);
  return { cols, rows, overlap: TILE_OVERLAP, full: true };
}

/**
 * 保存した設定を読む。テストでは storage・location・history を差し替える (既定はブラウザのもの)。
 * storage は try の中で取り出す: 使えない環境 (プライベートモードなど) では、localStorage を
 * 読むだけで例外になることがある。
 */
export function loadSettings({ storage, location = globalThis.location, history = globalThis.history } = {}) {
  let saved = {};
  try {
    saved = JSON.parse((storage ?? globalThis.localStorage).getItem(STORAGE_KEY) || "{}");
  } catch { /* 初回・プライベートモード */ }
  const s = { ...DEFAULTS, ...saved };
  // 以前の既定 960 など、選べる大きさ以外は「自動」にする (自動のカメラは 960 なので、監視は変わらない)。
  // トークン付きの URL で開くと既定もまとめて保存されるので、こうしないと「自動」にならない
  s.maxSide = parseMaxSide(s.maxSide);
  s.tiles = parseTiles(s.tiles);
  s.sound = parseSound(s.sound);
  // 以前の「このブラウザの中で検出」(transport: "browser") は、「見張る場所」の「このスマホ」にする
  if (saved.place === undefined && s.transport === "browser") s.place = "phone";
  s.place = parsePlace(s.place);
  s.source = parseSource(s.source);
  s.transport = parseTransport(s.transport);
  s.showDetails = s.showDetails === true; // 状態の欄の「詳しく」を開いているか
  // https://example.com/#token=xxx&camera=garden で開いたら保存して URL から消す。
  // # 以降 (フラグメント) はサーバーに送られないので、アクセスログにトークンが残らない
  const params = new URLSearchParams(location.hash.slice(1));
  if (params.has("token")) s.token = params.get("token");
  if (params.has("camera")) s.cameraId = params.get("camera");
  if (params.has("token") || params.has("camera")) {
    history.replaceState(null, "", location.pathname + location.search);
    saveSettings(s, storage);
  }
  return s;
}

/** 設定を保存する (保存できなくても動かす)。 */
export function saveSettings(s, storage) {
  try {
    (storage ?? globalThis.localStorage).setItem(STORAGE_KEY, JSON.stringify(s));
  } catch { /* 保存できなくても動かす */ }
}

/**
 * 設定の画面の入力 (form.elements) から、保存する設定を作る。
 * 設定の画面にない値 (「詳しく」を開いているか) は、今の設定 current から引き継ぐ。
 */
export function settingsFromForm(f, current = DEFAULTS) {
  return {
    ...current,
    cameraId: f.cameraId.value.trim() || DEFAULTS.cameraId,
    interval: Math.max(1, Number(f.interval.value) || DEFAULTS.interval),
    source: parseSource(f.source.value),
    place: parsePlace(f.place.value),
    transport: parseTransport(f.transport.value),
    backend: f.backend.value,
    tiles: parseTiles(f.tiles.value),
    maxSide: parseMaxSide(f.maxSide.value),
    facing: f.facing.value,
    sound: parseSound(f.sound.value),
    token: f.token.value.trim(),
  };
}
