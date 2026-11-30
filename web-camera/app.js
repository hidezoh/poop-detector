// 古いスマホをペットカメラにする PWA。
// カメラ映像から一定間隔でフレームを JPEG にしてサーバーへ送り、返ってきた検出結果を重ねて表示する。
// - カメラ (getUserMedia) は HTTPS か localhost でしか使えない
// - サーバー (poop-detector-server) と同じオリジンから配信される前提 (API は相対パス)

const $ = (id) => document.getElementById(id);
const video = $("video");
const overlay = $("overlay");
const stage = $("stage");
const toggleBtn = $("toggle");
const settingsDialog = $("settings");
const settingsForm = $("settingsForm");

const STORAGE_KEY = "poop-camera-settings";
const DEFAULTS = { cameraId: "phone", interval: 3, transport: "ws", maxSide: 960, facing: "environment", token: "" };

let settings = loadSettings();
let running = false;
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
let showingStill = false; // 「画像を選んで検出」の画像を表示中

// ---------- 設定 ----------

function loadSettings() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}"); } catch { /* 初回・プライベートモード */ }
  const s = { ...DEFAULTS, ...saved };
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

$("settingsBtn").addEventListener("click", () => {
  for (const [k, v] of Object.entries(settings)) {
    if (settingsForm.elements[k]) settingsForm.elements[k].value = v;
  }
  settingsDialog.showModal();
});

settingsDialog.addEventListener("close", async () => {
  if (settingsDialog.returnValue !== "save") return;
  const f = settingsForm.elements;
  settings = {
    cameraId: f.cameraId.value.trim() || DEFAULTS.cameraId,
    interval: Math.max(1, Number(f.interval.value) || DEFAULTS.interval),
    transport: f.transport.value,
    maxSide: Number(f.maxSide.value),
    facing: f.facing.value,
    token: f.token.value.trim(),
  };
  saveSettings(settings);
  if (running) { await stop(); await start(); } // 設定を反映して再起動
});

// ---------- 状態表示 ----------

function setState(text, kind = "idle") {
  $("state").textContent = text;
  $("dot").className = `dot ${kind}`;
}

function showResult(r, elapsedMs) {
  lastResult = r;
  lastResultAt = performance.now();
  $("metrics").textContent =
    `検出 ${r.detections.length} 件 / 推論 ${r.inference_ms} ms / 往復 ${Math.round(elapsedMs)} ms`;
  if (r.notified.length) {
    const last = $("last");
    last.textContent = `🔔 ${new Date().toLocaleTimeString()} に通知: ${r.notified.join(", ")}`;
    last.className = "alert";
    navigator.vibrate?.(200);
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
    const label = `${d.label} ${(d.confidence * 100).toFixed(0)}%`;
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

function captureJpeg(source = video, sw = video.videoWidth, sh = video.videoHeight) {
  const ratio = Math.min(1, settings.maxSide / Math.max(sw, sh));
  captureCanvas.width = Math.round(sw * ratio);
  captureCanvas.height = Math.round(sh * ratio);
  captureCanvas.getContext("2d").drawImage(source, 0, 0, captureCanvas.width, captureCanvas.height);
  return new Promise((resolve) => captureCanvas.toBlob(resolve, "image/jpeg", 0.85));
}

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
  showResult(await res.json(), performance.now() - started);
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
  timer = setTimeout(tick, settings.interval * 1000);
  if (inFlight || !video.videoWidth) return;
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
      await sendHttp(blob);
      setState("監視中 (HTTP)", "ok");
      inFlight = false;
    }
  } catch (e) {
    inFlight = false;
    setState(`エラー: ${e.message}`, "error");
  }
}

// ---------- 画面を消さない (Wake Lock) ----------

async function requestWakeLock() {
  try {
    wakeLock = await navigator.wakeLock?.request("screen");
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

// ---------- デモ: 画像を選んで検出 (通知は送らない) ----------

$("upload").addEventListener("change", async (ev) => {
  const file = ev.target.files?.[0];
  ev.target.value = ""; // 同じ画像をもう一度選べるように
  if (!file) return;
  if (running) await stop();
  hideStill();
  still.src = URL.createObjectURL(file);
  try {
    await still.decode();
  } catch {
    setState("画像を読み込めません", "error");
    hideStill();
    return;
  }
  showingStill = true;
  still.hidden = false;
  stage.classList.add("still");
  lastResult = null;
  drawOverlay();
  setState("検出中…", "busy");
  try {
    await sendHttp(await captureJpeg(still, still.naturalWidth, still.naturalHeight), { notify: false });
    const n = lastResult.detections.length;
    setState(n ? `画像から ${n} 件検出しました (通知は送りません)` : "画像からは検出されませんでした", n ? "ok" : "idle");
    $("last").textContent = "";
  } catch (e) {
    setState(`エラー: ${e.message}`, "error");
  }
});

async function start() {
  hideStill();
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    setState("カメラを使うには HTTPS で開いてください", "error");
    return;
  }
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: settings.facing, width: { ideal: 1280 }, height: { ideal: 720 } },
      audio: false,
    });
  } catch (e) {
    setState(`カメラを起動できません: ${e.name}`, "error");
    return;
  }
  video.srcObject = stream;
  await video.play();
  running = true;
  stage.classList.add("running");
  toggleBtn.textContent = "監視を停止";
  await requestWakeLock();
  if (settings.transport === "ws") {
    setState("接続中…", "busy");
    wsRetry = 0;
    connectWs();
  } else {
    setState("監視中 (HTTP)", "ok");
  }
  tick();
}

async function stop() {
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
  await wakeLock?.release().catch(() => {});
  wakeLock = null;
  lastResult = null;
  drawOverlay();
  stage.classList.remove("running");
  toggleBtn.textContent = "監視を開始";
  setState("停止中");
}

toggleBtn.addEventListener("click", () => (running ? stop() : start()));

// ---------- PWA ----------

if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("sw.js").catch(() => {});
}

fetch("api/health")
  .then((r) => r.json())
  .then((h) => {
    $("metrics").textContent = `検出対象: ${h.target_classes.join(", ") || "すべて"}`;
    if (h.auth_required && !settings.token) setState("トークンを設定してください", "error");
  })
  .catch(() => setState("サーバーに接続できません", "error"));
