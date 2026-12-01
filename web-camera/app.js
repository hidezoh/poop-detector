// 古いスマホをペットカメラにする PWA。
// 検出は 2 通り:
//  - サーバーで検出: 一定間隔でフレームを JPEG にして送り、返ってきた結果を重ねて表示する
//    (poopcam-server と同じオリジンから配信される前提。API は相対パス)
//  - このブラウザの中で検出: ONNX Runtime Web (WebGPU / WebAssembly) で端末内だけで推論する。
//    サーバー不要・映像は端末の外に出ない
// - 通知の条件を満たしたら、この端末でも音 (設定で選ぶ。既定はずんだもんの声) とバイブで知らせる
// - カメラ (getUserMedia) は HTTPS か localhost でしか使えない

import { BrowserDetector, Gate } from "./detector.js";
import { ALERT_SOUNDS, playAlert } from "./sounds.js";

const $ = (id) => document.getElementById(id);
const video = $("video");
const overlay = $("overlay");
const stage = $("stage");
const toggleBtn = $("toggle");
const settingsDialog = $("settings");
const settingsForm = $("settingsForm");

const STORAGE_KEY = "poop-camera-settings";
const DEFAULTS = {
  cameraId: "phone", interval: 3, transport: "ws", backend: "auto", tiles: "1x1", maxSide: "auto",
  facing: "environment", sound: "zundamon", token: "",
};
const parseSound = (v) => (ALERT_SOUNDS.includes(v) ? v : DEFAULTS.sound);
// 1 回見つけたら、すぐ知らせる (サーバーの既定 MIN_CONSECUTIVE_HITS=1 と同じ)。同じ種類は 60 秒あける
const MIN_HITS = 1;
// 「送信画像の長辺」で選べる大きさ (ほかは「自動」)
const MAX_SIDES = [640, 1280, 1920, 3840];
// ブラウザ内検出のタイル分割で選べる「列x行」(ほかは分けない)。サーバーの DETECT_TILE_COLS / ROWS と同じ意味
const TILE_LAYOUTS = ["1x1", "2x2", "3x2", "4x2", "4x3"];
const parseTiles = (v) => (TILE_LAYOUTS.includes(v) ? v : "1x1");
/** ブラウザ内検出に渡すタイルの数。重なりはサーバーの既定 (DETECT_TILE_OVERLAP=0.2) と同じ。 */
function tileOptions() {
  const [cols, rows] = settings.tiles.split("x").map(Number);
  return { cols, rows, overlap: 0.2 };
}
// 「自動」のときの長辺。選んだ画像・動画は、縮めると小さなフンの細部が消えて見落とすことがあるので、
// 元の大きさで送る (4K まで)。カメラは送り続けるので軽くする (以前の既定と同じ 960)
const AUTO_MAX_SIDE = { file: 3840, camera: 960 };
// 送る画像の大きさの上限。サーバーが受け取る上限 (MAX_UPLOAD_BYTES、既定 5MB) より少し小さくし、
// 超えたら縮めて作り直す
const UPLOAD_LIMIT_BYTES = 4 * 1024 * 1024;
const MIN_SIDE = 640;
// 画面に出すときの名前。クラス名 (通知の判定に使う) はそのままにして、表示だけ変える。
// ここにないクラスは、クラス名のまま出す。サーバーの通知文 (pipeline.DISPLAY_LABELS) と同じ
const DISPLAY_LABELS = { Poop: "💩" };
const displayLabel = (label) => DISPLAY_LABELS[label] ?? label;
const MODEL_URL = "vendor/model.onnx";
const NAMES_URL = "vendor/model.json";

let settings = loadSettings();
let running = false;
let starting = false;          // start() の途中 (カメラの許可待ちなど)
// start()・stop()・画像の検出のたびに増やす。待つ間に番号が変わった処理は、続きや結果の表示をやめる
let startId = 0;
let stream = null;
let timer = null;
let inFlight = false;          // 前の結果が返るまで次を送らない (回線・サーバーの詰まり防止)
let ws = null;
let wsRetry = 0;
let wakeLock = null;
let lastResult = null;
let lastResultAt = 0;
const captureCanvas = document.createElement("canvas");
const still = $("still");
let showingStill = false; // 「画像・動画を選んで検出」の画像を表示中
// 「画像・動画を選んで検出」の動画を流している (カメラの代わり)。通知は送らず、
// 「何回続けて見つけたら通知になるか」は videoGate で、動画の再生位置を時計にして数える
let fileVideo = false;
let fileVideoUrl = null;
let videoGate = null;
let videoStats = null;
let serverless = false;   // 検出サーバーがない (静的ホスティングなど) → ブラウザ内で検出する
let detectorPromise = null;
let audioCtx = null;
const gate = new Gate({ minHits: MIN_HITS, cooldownSec: 60 });

const useBrowser = () => settings.transport === "browser" || serverless;

/** モデルと ONNX Runtime Web を最初の 1 回だけ読み込む。 */
function getDetector() {
  detectorPromise ??= BrowserDetector.create({
    modelUrl: MODEL_URL,
    namesUrl: NAMES_URL,
    backend: settings.backend,
    onStatus: (t) => setState(t, "busy"),
  }).catch((e) => {
    detectorPromise = null; // 次の操作でやり直せるように
    throw e;
  });
  return detectorPromise;
}

/** 読み込んだ検出器を捨て、ONNX Runtime のメモリを解放する (実行環境を変えたとき)。 */
async function releaseDetector() {
  const pending = detectorPromise;
  detectorPromise = null;
  if (!pending) return;
  try {
    await (await pending).release();
  } catch { /* 読み込みに失敗していた */ }
}

async function fetchModelInfo() {
  const res = await fetch(NAMES_URL);
  if (!res.ok) throw new Error(`vendor/model.json がありません (${res.status})`);
  return res.json();
}

/**
 * 検出サーバーがあるかを確かめて serverless を決める (読み込み時と、監視・画像の検出を始めるたび)。
 * 一度つながらなかっただけで、そのあとずっとブラウザ内の検出 (LINE / FCM に通知しない) に
 * ならないように、毎回確かめ直す。
 * 戻り値: { health } サーバーあり / { model } サーバーなし・モデルあり / {} どちらもない
 */
async function probeServer() {
  try {
    const res = await fetch("api/health", { cache: "no-store" });
    if (!res.ok) throw new Error(String(res.status));
    const health = await res.json(); // 静的ホスティングが HTML を返したときはここで失敗する
    serverless = false;
    return { health };
  } catch { /* 検出サーバーがない (静的ホスティングなど) */ }
  try {
    const model = await fetchModelInfo();
    serverless = true;
    return { model };
  } catch {
    serverless = false;
    return {};
  }
}

/**
 * 検出したときの音を鳴らす準備。スマホのブラウザは、ユーザーの操作 (ボタンを押すなど) の中で作った
 * AudioContext でないと音を出さないので、監視の開始・動画の選択・「音を試す」のときに呼ぶ。
 */
function ensureAudio() {
  // iPhone (Safari 16.4 以降) は、消音モードでも鳴らす (知らせるための音なので)
  if (navigator.audioSession) navigator.audioSession.type = "playback";
  audioCtx ??= new (window.AudioContext || window.webkitAudioContext)();
  audioCtx.resume?.();
  return audioCtx;
}

/** 設定で選んだ音を鳴らす。鳴らせなくても検出は続ける。 */
function alertSound() {
  playAlert(audioCtx, settings.sound).catch((e) => {
    $("last").textContent += ` (音を鳴らせません: ${e.message})`;
  });
}

// ---------- 設定 ----------

function loadSettings() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}"); } catch { /* 初回・プライベートモード */ }
  const s = { ...DEFAULTS, ...saved };
  // 以前の既定 960 など、選べる大きさ以外は「自動」にする (自動のカメラは 960 なので、監視は変わらない)。
  // トークン付きの URL で開くと既定もまとめて保存されるので、こうしないと「自動」にならない
  s.maxSide = parseMaxSide(s.maxSide);
  s.tiles = parseTiles(s.tiles);
  s.sound = parseSound(s.sound);
  // https://example.com/#token=xxx&camera=garden で開いたら保存して URL から消す。
  // # 以降 (フラグメント) はサーバーに送られないので、アクセスログにトークンが残らない
  const params = new URLSearchParams(location.hash.slice(1));
  if (params.has("token")) s.token = params.get("token");
  if (params.has("camera")) s.cameraId = params.get("camera");
  if (params.has("token") || params.has("camera")) {
    history.replaceState(null, "", location.pathname + location.search);
    saveSettings(s);
  }
  return s;
}

function saveSettings(s) {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(s)); } catch { /* 保存できなくても動かす */ }
}

/** 「送信画像の長辺」の値 (数か文字列) を、選べる大きさの数か "auto" にする。 */
function parseMaxSide(v) {
  const n = Number(v);
  return MAX_SIDES.includes(n) ? n : "auto";
}

$("settingsBtn").addEventListener("click", () => {
  for (const [k, v] of Object.entries(settings)) {
    if (settingsForm.elements[k]) settingsForm.elements[k].value = v;
  }
  settingsDialog.showModal();
});

// 設定の画面で選んでいる音を、保存する前に鳴らしてみる
$("testSound").addEventListener("click", () => {
  const btn = $("testSound");
  playAlert(ensureAudio(), parseSound(settingsForm.elements.sound.value)).then(
    () => { btn.textContent = "音を試す"; },
    (e) => { btn.textContent = `鳴らせません: ${e.message}`; },
  );
});

settingsDialog.addEventListener("close", async () => {
  if (settingsDialog.returnValue !== "save") return;
  const f = settingsForm.elements;
  const previous = settings;
  settings = {
    cameraId: f.cameraId.value.trim() || DEFAULTS.cameraId,
    interval: Math.max(1, Number(f.interval.value) || DEFAULTS.interval),
    transport: f.transport.value,
    backend: f.backend.value,
    tiles: parseTiles(f.tiles.value),
    maxSide: parseMaxSide(f.maxSide.value),
    facing: f.facing.value,
    sound: parseSound(f.sound.value),
    token: f.token.value.trim(),
  };
  saveSettings(settings);
  // 選んだ動画を流している間は止めない (送信間隔・画像の大きさは、次のコマから新しい設定を使う)。
  // 止めて start() し直すと、動画ではなくカメラが起動してしまう
  const wasRunning = (running || starting) && !fileVideo;
  // 動画を流したまま、送信方法をサーバーへ変えたときは、サーバーがあるかを確かめ直す。
  // 「このブラウザの中で検出」で始めたときは確かめていないので、サーバーがない (静的ホスティング) のに
  // 送り続けてしまう。ないと分かれば、ブラウザの中での検出を続ける
  if (fileVideo && (running || starting) && settings.transport !== "browser"
      && settings.transport !== previous.transport) {
    await probeServer();
  }
  if (wasRunning) await stop();
  // 実行環境を変えたときだけ作り直す (送信間隔などを変えただけなら、モデルを読み直さない)
  if (settings.backend !== previous.backend) await releaseDetector();
  if (wasRunning) await start(); // 設定を反映して再起動
});

// ---------- 状態表示 ----------

function setState(text, kind = "idle") {
  $("state").textContent = text;
  $("dot").className = `dot ${kind}`;
}

function showResult(r, elapsedMs) {
  lastResult = r;
  lastResultAt = performance.now();
  $("metrics").textContent = r.local
    ? `検出 ${r.detections.length} 件 / 推論 ${r.inference_ms} ms (${r.backend}${r.tiles > 1 ? `、タイル ${r.tiles}` : ""})`
    : `検出 ${r.detections.length} 件 / 推論 ${r.inference_ms} ms / 往復 ${Math.round(elapsedMs)} ms`;
  if (r.notified.length) {
    const last = $("last");
    last.textContent = fileVideo
      ? `🔔 動画の ${formatTime(r.videoTime)} で、通知の条件を満たしました (確認用なので送っていません): ${r.notified.map(displayLabel).join(", ")}`
      : `🔔 ${new Date().toLocaleTimeString()} に${r.local ? "検出" : "通知"}: ${r.notified.map(displayLabel).join(", ")}`;
    last.className = "alert";
    navigator.vibrate?.([200, 100, 200]);
    alertSound();
  }
  drawOverlay();
}

// ---------- オーバーレイ ----------

function drawOverlay() {
  const dpr = window.devicePixelRatio || 1;
  const w = stage.clientWidth;
  const h = stage.clientHeight;
  overlay.width = w * dpr;
  overlay.height = h * dpr;
  const ctx = overlay.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const r = lastResult;
  const [mw, mh] = mediaSize();
  if (!r || !mw) return;
  // カメラの古い結果は消す (送信間隔の 2.5 倍を過ぎたら)。選んだ画像の結果は残す
  if (!showingStill && performance.now() - lastResultAt > settings.interval * 2500) return;

  // video / img は object-fit: contain なので、表示されている映像の位置と倍率を求める
  const scale = Math.min(w / mw, h / mh);
  const offX = (w - mw * scale) / 2;
  const offY = (h - mh * scale) / 2;
  const k = (mw / r.width) * scale; // 送信画像座標 → 画面座標

  ctx.lineWidth = 3;
  ctx.font = "bold 15px system-ui, sans-serif";
  for (const d of r.detections) {
    const [x1, y1, x2, y2] = d.box;
    const x = offX + x1 * k;
    const y = offY + y1 * k;
    const bw = (x2 - x1) * k;
    const bh = (y2 - y1) * k;
    const color = r.notified.includes(d.label) ? "#ff5a4e" : "#e8a33d";
    ctx.strokeStyle = color;
    ctx.strokeRect(x, y, bw, bh);
    const label = `${displayLabel(d.label)} ${(d.confidence * 100).toFixed(0)}%`;
    const tw = ctx.measureText(label).width + 10;
    const tx = Math.max(0, Math.min(x, w - tw)); // 画面端でラベルが切れないように
    const ty = y > 22 ? y - 22 : y;
    ctx.fillStyle = color;
    ctx.fillRect(tx, ty, tw, 22);
    ctx.fillStyle = "#1a1411";
    ctx.fillText(label, tx + 5, ty + 16);
  }
}

window.addEventListener("resize", drawOverlay);

function mediaSize() {
  return showingStill ? [still.naturalWidth, still.naturalHeight] : [video.videoWidth, video.videoHeight];
}

// ---------- キャプチャと送信 ----------

/**
 * 映像・画像を JPEG にする。長辺は「送信画像の長辺」まで縮める (大きくはしない)。「自動」なら、
 * 選んだ画像 (still) と選んだ動画は元の大きさ、カメラは軽い大きさにする。
 * サーバーが受け取れない大きさになったら、縮めて作り直す。
 */
async function captureJpeg(source = video, sw = video.videoWidth, sh = video.videoHeight) {
  const fromFile = source === still || fileVideo;
  const limit = settings.maxSide === "auto" ? AUTO_MAX_SIDE[fromFile ? "file" : "camera"] : settings.maxSide;
  const longSide = Math.max(sw, sh);
  let side = Math.min(limit, longSide);
  for (;;) {
    const ratio = side / longSide;
    captureCanvas.width = Math.round(sw * ratio);
    captureCanvas.height = Math.round(sh * ratio);
    captureCanvas.getContext("2d").drawImage(source, 0, 0, captureCanvas.width, captureCanvas.height);
    const blob = await new Promise((resolve) => captureCanvas.toBlob(resolve, "image/jpeg", 0.85));
    if (!blob || blob.size <= UPLOAD_LIMIT_BYTES || side <= MIN_SIDE) return blob;
    side = Math.max(MIN_SIDE, Math.round(side * 0.75));
  }
}

/** 画像を送って検出結果を返す。表示は呼び出し側が、その監視・画像の検出が続いているか確かめてから行う。 */
async function sendHttp(blob, { notify = true } = {}) {
  const body = new FormData();
  body.append("image", blob, "frame.jpg");
  body.append("camera_id", settings.cameraId);
  if (!notify) body.append("notify", "false");
  const headers = settings.token ? { Authorization: `Bearer ${settings.token}` } : {};
  const started = performance.now();
  const res = await fetch("api/detect", { method: "POST", body, headers });
  if (res.status === 401) throw new Error("トークンが違います (設定を確認)");
  if (!res.ok) throw new Error(`サーバーエラー ${res.status}`);
  const result = await res.json();
  return { result, elapsedMs: performance.now() - started };
}

let wsSentAt = 0;
let wsReady = false; // 認証が通ったら true
let wsRetryTimer = null;

function connectWs() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const q = new URLSearchParams({ camera_id: settings.cameraId });
  const url = `${proto}://${location.host}${location.pathname.replace(/[^/]*$/, "")}ws/detect?${q}`;
  wsReady = false;
  const sock = new WebSocket(url);
  ws = sock;
  sock.binaryType = "arraybuffer";
  // 停止や再接続で置き換えた古いソケットのイベントは無視する
  // (古いソケットが後から開いたり閉じたりして、今のソケットの状態を壊さないように)
  const current = () => ws === sock;
  // トークンは URL に入れず (ログに残るため)、接続直後の最初のメッセージで送る
  sock.onopen = () => {
    if (!current()) return;
    sock.send(JSON.stringify({ token: settings.token || "" }));
    setState("認証中…", "busy");
  };
  sock.onmessage = (ev) => {
    if (!current()) return;
    const r = JSON.parse(ev.data);
    if (r.ready) { wsReady = true; wsRetry = 0; setState("監視中 (WebSocket)", "ok"); return; }
    inFlight = false;
    if (r.error) { setState(`エラー: ${r.error}`, "error"); return; }
    setState("監視中 (WebSocket)", "ok");
    showResult(r, performance.now() - wsSentAt);
  };
  sock.onclose = (ev) => {
    if (!current()) return;
    inFlight = false;
    wsReady = false;
    if (!running) return;
    if (ev.code === 1008) { setState("トークンが違います (設定を確認)", "error"); return; }
    // 指数バックオフで再接続 (最大 30 秒)
    const wait = Math.min(30000, 1000 * 2 ** wsRetry++);
    setState(`再接続待ち (${Math.round(wait / 1000)} 秒)`, "error");
    wsRetryTimer = setTimeout(() => {
      wsRetryTimer = null;
      if (running) connectWs();
    }, wait);
  };
}

async function tick() {
  if (!running) return;
  if (fileVideo && video.ended) {
    // 送ったコマの結果を待ってから、まとめを出す (待たずに終えると、最後のコマが数えられない)
    if (inFlight) timer = setTimeout(tick, 200);
    else finishFileVideo();
    return;
  }
  timer = setTimeout(tick, settings.interval * 1000);
  if (inFlight || !video.videoWidth) return;
  // 推論や送信を待つ間に停止 (と再開) したら、その結果は捨てる。表示・音・通知の判定を変えず、
  // inFlight も新しい監視のものなので触らない (stop() が解除し、再開後は新しい監視が使う)
  const id = startId;
  const current = () => running && id === startId;
  if (useBrowser()) {
    inFlight = true;
    try {
      const det = await getDetector();
      if (!current()) return;
      const at = video.currentTime; // 選んだ動画なら、このコマの再生位置で判定する
      const r = await det.detect(video, video.videoWidth, video.videoHeight, tileOptions());
      if (!current()) return;
      Object.assign(r, { local: true, backend: det.backend === "webgpu" ? "WebGPU" : "WebAssembly" });
      if (fileVideo) judgeVideoFrame(r, at);
      else r.notified = gate.update(r.detections.map((d) => d.label));
      setState(fileVideo ? fileVideoState() : `監視中 (このブラウザの中 / ${r.backend})`, "ok");
      showResult(r, r.inference_ms);
    } catch (e) {
      if (current()) setState(`エラー: ${e.message}`, "error");
    } finally {
      if (id === startId) inFlight = false;
    }
    return;
  }
  if (fileVideo) {
    // 選んだ動画は、通知を送らずに (notify=false)、HTTP で 1 コマずつサーバーで確かめる
    inFlight = true;
    try {
      const at = video.currentTime; // 結果が返るころには先へ進んでいるので、撮った時点の再生位置を覚えておく
      const { result, elapsedMs } = await sendHttp(await captureJpeg(), { notify: false });
      if (!current()) return;
      judgeVideoFrame(result, at);
      setState(fileVideoState(), "ok");
      showResult(result, elapsedMs);
    } catch (e) {
      if (current()) setState(`エラー: ${e.message}`, "error");
    } finally {
      if (id === startId) inFlight = false;
    }
    return;
  }
  if (settings.transport === "ws" && (ws?.readyState !== WebSocket.OPEN || !wsReady)) return;

  inFlight = true;
  const sock = ws;
  try {
    const blob = await captureJpeg();
    if (settings.transport === "ws") {
      const data = await blob.arrayBuffer();
      // 画像を作っている間に停止・再接続した (inFlight はそちらで解除済み)
      if (sock !== ws) return;
      if (sock.readyState !== WebSocket.OPEN) { inFlight = false; return; }
      wsSentAt = performance.now();
      sock.send(data); // inFlight は onmessage で解除
    } else {
      setState("送信中…", "busy");
      const { result, elapsedMs } = await sendHttp(blob);
      if (!current()) return;
      setState("監視中 (HTTP)", "ok");
      showResult(result, elapsedMs);
      inFlight = false;
    }
  } catch (e) {
    if (!current()) return;
    inFlight = false;
    setState(`エラー: ${e.message}`, "error");
  }
}

// ---------- 画面を消さない (Wake Lock) ----------

async function requestWakeLock() {
  const id = startId;
  try {
    const lock = await navigator.wakeLock?.request("screen");
    if (!lock) return;
    // 取得を待つ間に停止した: 止めたあとも画面が消えなくならないように、すぐ返す
    if (id !== startId || !running) { await lock.release(); return; }
    const old = wakeLock;
    wakeLock = lock;
    old?.release().catch(() => {});
  } catch { /* 非対応端末: 端末設定で自動ロックをオフにしてもらう */ }
}

document.addEventListener("visibilitychange", () => {
  // 画面がバックグラウンドから戻ったら Wake Lock を取り直す
  if (document.visibilityState === "visible" && running) requestWakeLock();
});

// ---------- 開始 / 停止 ----------

function hideStill() {
  showingStill = false;
  still.hidden = true;
  stage.classList.remove("still");
  if (still.src) URL.revokeObjectURL(still.src);
  still.removeAttribute("src");
}

// ---------- 確認用: 動画を選んで検出 (カメラの代わりに流す。通知は送らない) ----------

const formatTime = (sec) => {
  const s = Math.max(0, Math.floor(sec || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
};

const isVideoFile = (file) =>
  file.type.startsWith("video/") || /\.(mp4|mov|m4v|webm)$/i.test(file.name);

function clearFileVideo() {
  if (!fileVideoUrl) return;
  video.removeAttribute("src");
  video.load(); // 読み込んでいた動画を手放す
  URL.revokeObjectURL(fileVideoUrl);
  fileVideoUrl = null;
  fileVideo = false;
}

/**
 * 選んだ動画の 1 コマの結果を、そのコマを撮った時点の再生位置 at (秒) で判定して数える。
 * 結果が返るのは、送信や推論の時間の分だけあとなので、今の再生位置は使わない。
 */
function judgeVideoFrame(r, at) {
  r.videoTime = at;
  r.notified = videoGate.update(r.detections.map((d) => d.label), at);
  videoStats.frames += 1;
  if (r.detections.length) videoStats.detected += 1;
  if (r.notified.length) {
    videoStats.notified += 1;
    videoStats.firstNotifiedAt ??= at;
  }
}

function fileVideoState() {
  const s = videoStats;
  return `動画を検出中 ${formatTime(video.currentTime)} / ${formatTime(video.duration)} ` +
    `(送ったコマ ${s.frames}・検出あり ${s.detected})`;
}

/** 動画の終わり。最後のコマは表示したまま、結果をまとめて出す。 */
function finishFileVideo() {
  running = false;
  clearTimeout(timer);
  inFlight = false;
  stage.classList.remove("running");
  toggleBtn.textContent = "監視を開始";
  const s = videoStats;
  const first = s.firstNotifiedAt === null ? "" : ` (最初は ${formatTime(s.firstNotifiedAt)})`;
  setState(`動画の終わり: 送ったコマ ${s.frames}、検出あり ${s.detected}、` +
    `通知の条件を満たした ${s.notified} 回${first}`, s.detected ? "ok" : "idle");
}

async function startFileVideo(file) {
  if (running || starting) await stop();
  const id = ++startId; // 待つ間に別の操作をしたら、この続きはやめる
  const current = () => id === startId;
  hideStill();
  clearFileVideo();
  fileVideoUrl = URL.createObjectURL(file);
  fileVideo = true;
  video.srcObject = null;
  video.src = fileVideoUrl;
  video.loop = false;
  starting = true;
  toggleBtn.textContent = "起動を中止";
  setState("動画を読み込み中…", "busy");
  const fail = (text) => {
    starting = false;
    toggleBtn.textContent = "監視を開始";
    clearFileVideo();
    setState(text, "error");
  };
  const cantPlay = (e) => `動画を再生できません: ${e.name} (この端末で再生できる形式か確かめてください)`;
  try {
    // 再生できる形式かを確かめて、検出の準備ができるまで止めておく (iOS は再生するまで読み込まない)
    await video.play();
    video.pause();
  } catch (e) {
    if (current()) fail(cantPlay(e));
    return;
  }
  if (!current()) return;
  // 検出の準備 (サーバーの確認、ブラウザ内ならモデルの読み込み) が済んでから、頭から再生する。
  // 準備の間も再生していると、その間のコマを検出しないまま進む (短い動画では最後まで)
  setState("検出の準備中…", "busy");
  try {
    if (settings.transport !== "browser") await probeServer();
    if (!current()) return;
    if (useBrowser()) await getDetector();
  } catch (e) {
    if (current()) fail(`エラー: ${e.message}`);
    return;
  }
  if (!current()) return;
  // サーバーの既定 (MIN_CONSECUTIVE_HITS=1、COOLDOWN_SEC=600) と同じ数え方を、動画の再生位置で行う
  // (時刻は、コマごとに judgeVideoFrame が、撮った時点の再生位置を渡す)
  videoGate = new Gate({ minHits: MIN_HITS, cooldownSec: 600 });
  videoStats = { frames: 0, detected: 0, notified: 0, firstNotifiedAt: null };
  lastResult = null;
  $("last").textContent = "";
  video.currentTime = 0;
  try {
    await video.play();
  } catch (e) {
    if (current()) fail(cantPlay(e));
    return;
  }
  if (!current()) return;
  starting = false;
  running = true;
  stage.classList.add("running");
  toggleBtn.textContent = "監視を停止";
  setState("動画を検出中…", "busy");
  tick();
}

// ---------- 確認用: 画像・動画を選んで検出 (通知は送らない) ----------

$("upload").addEventListener("change", async (ev) => {
  const file = ev.target.files?.[0];
  ev.target.value = ""; // 同じ画像をもう一度選べるように
  if (!file) return;
  if (isVideoFile(file)) {
    ensureAudio(); // 動画で通知の条件を満たしたときに鳴らすため、選んだ直後に用意する
    await startFileVideo(file);
    return;
  }
  if (running || starting) await stop();
  // この画像の検出の番号。待つ間に監視を始めたり別の画像を選んだりしたら、この結果は表示しない
  const id = ++startId;
  const current = () => id === startId;
  hideStill();
  clearFileVideo(); // 終わった動画の最後のコマが、画像の後ろに残らないように
  still.src = URL.createObjectURL(file);
  try {
    await still.decode();
  } catch {
    if (!current()) return;
    setState("画像を読み込めません", "error");
    hideStill();
    return;
  }
  if (!current()) return;
  showingStill = true;
  still.hidden = false;
  stage.classList.add("still");
  lastResult = null;
  drawOverlay();
  setState("検出中…", "busy");
  try {
    if (settings.transport !== "browser") await probeServer();
    if (!current()) return;
    let r;
    let elapsedMs;
    if (useBrowser()) {
      const det = await getDetector();
      if (!current()) return;
      setState("検出中…", "busy");
      r = await det.detect(still, still.naturalWidth, still.naturalHeight, tileOptions());
      Object.assign(r, { local: true, backend: det.backend === "webgpu" ? "WebGPU" : "WebAssembly" });
      elapsedMs = r.inference_ms;
    } else {
      ({ result: r, elapsedMs } = await sendHttp(
        await captureJpeg(still, still.naturalWidth, still.naturalHeight), { notify: false },
      ));
    }
    if (!current()) return;
    showResult(r, elapsedMs);
    const n = r.detections.length;
    setState(n ? `画像から ${n} 件検出しました (通知・音は出しません)` : "画像からは検出されませんでした", n ? "ok" : "idle");
    $("last").textContent = "";
  } catch (e) {
    if (current()) setState(`エラー: ${e.message}`, "error");
  }
});

async function start() {
  if (running || starting) return; // 起動は 1 つだけ (起動中のボタンは「起動を中止」)
  ensureAudio(); // ボタンを押した直後に用意する (カメラの許可を待ったあとだと、鳴らせない端末がある)
  const id = ++startId;
  const cancelled = () => id !== startId; // 起動の途中で stop() が呼ばれた
  hideStill();
  clearFileVideo(); // 選んだ動画の最後のコマが残っていれば片付ける
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    setState("カメラを使うには HTTPS で開いてください", "error");
    return;
  }
  starting = true;
  toggleBtn.textContent = "起動を中止";
  setState("カメラを起動中…", "busy");
  let media;
  try {
    media = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: settings.facing, width: { ideal: 1280 }, height: { ideal: 720 } },
      audio: false,
    });
  } catch (e) {
    if (cancelled()) return;
    starting = false;
    toggleBtn.textContent = "監視を開始";
    setState(`カメラを起動できません: ${e.name}`, "error");
    return;
  }
  if (cancelled()) { media.getTracks().forEach((t) => t.stop()); return; } // 許可を待つ間に中止された
  stream = media; // ここから先は stop() が解放する
  video.srcObject = stream;
  try {
    await video.play();
  } catch (e) {
    if (cancelled()) return;
    await stop();
    setState(`カメラの映像を再生できません: ${e.name}`, "error");
    return;
  }
  if (cancelled()) return;
  // サーバーが戻っていれば、ブラウザ内ではなくサーバーで検出する (LINE / FCM に通知できる)
  if (settings.transport !== "browser") await probeServer();
  if (cancelled()) return;
  starting = false;
  running = true;
  stage.classList.add("running");
  toggleBtn.textContent = "監視を停止";
  requestWakeLock();
  if (useBrowser()) {
    setState("モデルを読み込み中…", "busy"); // 初回は約 12MB + ONNX Runtime の読み込みがある
  } else if (settings.transport === "ws") {
    setState("接続中…", "busy");
    wsRetry = 0;
    connectWs();
  } else {
    setState("監視中 (HTTP)", "ok");
  }
  tick();
}

async function stop() {
  startId++; // 起動の途中なら、その start() の続きを止める
  starting = false;
  running = false;
  clearTimeout(timer);
  inFlight = false;
  clearTimeout(wsRetryTimer); // 再接続待ちが残っていると、次の開始のあとで 2 本目のソケットを作る
  wsRetryTimer = null;
  const sock = ws;
  ws = null; // 先に外しておくと、閉じたときのイベントは古いソケットのものとして無視される
  sock?.close();
  stream?.getTracks().forEach((t) => t.stop());
  stream = null;
  video.srcObject = null;
  clearFileVideo();
  // 解放は待たない (待つ間に次の start() が割り込んで、停止の表示と食い違わないように)
  wakeLock?.release().catch(() => {});
  wakeLock = null;
  lastResult = null;
  drawOverlay();
  stage.classList.remove("running");
  toggleBtn.textContent = "監視を開始";
  setState("停止中");
}

toggleBtn.addEventListener("click", () => (running || starting ? stop() : start()));

// ---------- PWA ----------

if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("sw.js").catch(() => {});
}

const showTargets = (info) => {
  $("metrics").textContent = `検出対象: ${(info.target_classes || info.names).join(", ") || "すべて"}`;
};

if (settings.transport === "browser") {
  // ブラウザ内で検出する設定なら、サーバーは要らない
  fetchModelInfo().then(showTargets)
    .catch(() => setState("vendor/ にモデルがありません (scripts/prepare_web.py)", "error"));
} else {
  probeServer().then(({ health, model }) => {
    if (health) {
      showTargets(health);
      if (health.auth_required && !settings.token) setState("トークンを設定してください", "error");
    } else if (model) {
      showTargets(model);
      setState("サーバーなし: このブラウザの中で検出します", "idle");
    } else {
      setState("サーバーに接続できません", "error");
    }
  });
}
