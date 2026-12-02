// 古いスマホをペットカメラにする PWA。
// 検出は 2 通り:
//  - サーバーで検出: 一定間隔でフレームを JPEG にして送り、返ってきた結果を重ねて表示する
//    (poopcam-server と同じオリジンから配信される前提。API は相対パス)
//  - このブラウザの中で検出: ONNX Runtime Web (WebGPU / WebAssembly) で端末内だけで推論する。
//    サーバー不要・映像は端末の外に出ない
// - 対象 (フン) が見えている間は、この端末で音 (設定で選ぶ。既定はずんだもんの声) とバイブを鳴らし続ける。
//   見えなくなるか、「音を止める」を押すと止まる (判定は alarm.js)
// - カメラ (getUserMedia) は HTTPS か localhost でしか使えない
// - 設定の「映像」で「サーバーにつないだカメラ」(Tapo など) を選ぶと、カメラの代わりに、サーバーから
//   検出の間隔ごとに 1 コマ受け取り (api/frame。relay.js)、このスマホの中で検出する (LINE / FCM には送らない)
// - このスマホの中で検出するモデルは、監視を始めるときと 1 時間ごとに vendor/model.json を取り直し、版が
//   変わっていたら、裏で新しい版を準備して、次の推論の前に差し替える (#40)。状態の欄に「使っている AI」を出す

import { Alarm, RINGING, SILENCED, clearSecFor, targetLabels } from "./alarm.js";
import {
  BrowserDetector, DetectorReleasedError, Gate, ModelMissingError, ModelTokenError, fetchModelInfo, modelKey,
} from "./detector.js";
import {
  CONNECTING_TEXT, MODEL_MISSING_NOTE, MODEL_MISSING_TEXT, MODEL_TOKEN_NOTE, PREPARING_TEXT, RELAY_CHECKING_TEXT,
  SERVER_LOST_TEXT, TOKEN_NEEDED_TEXT, TOKEN_WRONG_TEXT,
  alertText, backendName, boxLabel, detailRows, fileVideoStateText, finishText, foundText, frameErrorText, idleText,
  imageResultText, isVideoFile, modelCheckText, modelLineText, placeHintText, placeholderText, reconnectingText,
  relayUnavailableText, resultText, silencedText, sourceHintText, stopAlarmText, targetsText, tileText, watchingText,
} from "./format.js";
import {
  boxToScreen, captureLongSide, labelPosition, nextCaptureSide, overlayTransform, scaledSize, tileSeams,
} from "./geometry.js";
import { FrameError, fetchCameras, fetchFrame, framePath, waitedKind } from "./relay.js";
import { loadSettings, parseSound, saveSettings, settingsFromForm, tileOptions } from "./settings.js";
import { playAlert } from "./sounds.js";

const $ = (id) => document.getElementById(id);
const video = $("video");
const overlay = $("overlay");
const stage = $("stage");
const toggleBtn = $("toggle");
const settingsDialog = $("settings");
const settingsForm = $("settingsForm");
const stopAlarmBtn = $("stopAlarm");
const detailsBox = $("details");
const frameView = $("frame"); // サーバーにつないだカメラから受け取ったコマ
const sourceSelect = settingsForm.elements.source;
const serverSourceOption = sourceSelect.querySelector('option[value="server"]');

// 選んだ動画で「通知の条件を満たした」かを数える (サーバーの既定 MIN_CONSECUTIVE_HITS=1 と同じ)
const MIN_HITS = 1;
const VIBRATION = [200, 100, 200];
const VIBRATION_SEC = 0.5;
// ブラウザ内検出のモデルの情報 (クラス名・版・SHA-256・モデルの場所)。モデルの URL は版ごとに変わる (#40)
const MODEL_INFO_URL = "vendor/model.json";
// 新しい版のモデルがないかを確かめる間隔 (監視を始めるときにも確かめる)
const MODEL_CHECK_SEC = 3600;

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
// サーバーがないのは、つながらないため (応答がない・5xx)。false なら、サーバーのない静的ホスティング (公開版)
let serverDown = false;
let detectorPromise = null;
let detectorReady = false; // 検出器を読み込み終えた (「AI を準備しています」を出さない)
let detectorGen = 0;       // 検出器を捨てるたびに増やす (準備している途中の新しい版も使わない)
let nextDetector = null;   // 裏で準備した新しい版の検出器。次の推論の前 (getDetector) に差し替える
let modelCheck = null;     // 新しい版を確かめている間の Promise (同時に 2 つ確かめない)
let modelCheckedAt = null; // 最後に確かめた時刻 (performance.now())
let audioCtx = null;
// 見えている間、音を鳴らし続ける (監視・選んだ動画を始めるたびに作り直す)
let alarm = null;
let serverTargets = null; // サーバーの対象のクラス (/api/health の target_classes)
let soundError = false;   // 鳴らせなかったことを、1 回だけ表示する
let targetsLine = "—";    // 結果の行に、監視していないときに出す「見つけるもの」
let modelInfo = null;     // ブラウザ内検出のモデル (読み込んだ検出器の vendor/model.json。読み込む前は最新のもの)
let serverModel = null;   // サーバーのモデル (/api/health の model)
// サーバーにつないだカメラの映像で監視している間は、コマを取る場所 (api/frame)。それ以外は null
let relayFrom = null;
let lastSeq = null;       // 最後に検出したコマの番号 (X-Frame-Seq)。同じ番号のコマは検出し直さない
let startingSince = null; // サーバーが「カメラにつないでいるところ」(503 starting) を返し始めた時刻
let cameraCheck = null;   // サーバーにつないだカメラがあるかを、最後に確かめた結果 (relay.js の fetchCameras)
let cameraCheckId = 0;
// 状態の欄の「詳しく」に出す技術的な情報 (サーバーを確かめた結果・AI の準備の段階・最後の結果・エラー・
// サーバーにつないだカメラの最後のコマ)
const diag = { server: null, loading: null, result: null, error: null, note: null, frame: null };

/**
 * 見張る場所 (format.js の watchingText など)。「サーバー」を選んでいても、サーバーがなければこのスマホの中で
 * 検出する。サーバーのない公開版は "phone"、サーバーにつながらないときは "fallback"。
 */
function place() {
  if (settings.place === "phone") return "phone";
  if (serverless) return serverDown ? "fallback" : "phone";
  return "server";
}
const useBrowser = () => place() !== "server";
/** 監視で見張る場所。「映像」がサーバーにつないだカメラなら、その映像をこのスマホの中で検出する ("relay")。 */
const watchPlace = () => (settings.source === "server" ? "relay" : place());

/**
 * このスマホの中で使う検出器。モデルと ONNX Runtime Web は、最初の 1 回だけ読み込む (読み込みの段階は「詳しく」に
 * 出す)。新しい版を裏で準備してあれば、ここで差し替える (推論の切れ目。#40)。
 */
function getDetector() {
  // 選んだ動画を検出している間は替えない (1 本の動画の集計に、2 つの版の結果を混ぜない)
  if (nextDetector && !fileVideo) swapDetector();
  if (detectorPromise) return detectorPromise;
  const gen = detectorGen;
  const pending = BrowserDetector.create({
    infoUrl: MODEL_INFO_URL,
    token: settings.token,
    backend: settings.backend,
    onStatus: (t) => {
      diag.loading = t;
      setState(PREPARING_TEXT, "busy");
    },
  }).then((det) => {
    if (gen === detectorGen) {
      detectorReady = true;
      diag.loading = null;
      modelInfo = det.info;
      modelCheckedAt = performance.now(); // 最新の model.json で読み込んだ
    }
    return det;
  }, (e) => {
    if (detectorPromise === pending) detectorPromise = null; // 次の操作でやり直せるように
    diag.loading = null;
    throw e;
  });
  detectorPromise = pending;
  return pending;
}

/** 裏で準備した新しい版に差し替え、前の版を解放する (受け付けた推論が終わってから。detector.js の release)。 */
function swapDetector() {
  const det = nextDetector;
  const old = detectorPromise;
  nextDetector = null;
  detectorPromise = Promise.resolve(det);
  detectorReady = true;
  modelInfo = det.info;
  diag.modelCheck = modelCheckText("switched", { info: det.info });
  showModel();
  old?.then((d) => d.release()).catch(() => {});
}

/** 読み込んだ検出器を捨て、ONNX Runtime のメモリを解放する (実行環境を変えたとき)。 */
async function releaseDetector() {
  const pending = detectorPromise;
  const next = nextDetector;
  detectorGen++;
  detectorPromise = null;
  nextDetector = null;
  detectorReady = false;
  next?.release().catch(() => {});
  if (!pending) return;
  try {
    await (await pending).release();
  } catch { /* 読み込みに失敗していた */ }
}

/**
 * vendor/model.json を読む (見つけるもの・使っている AI を出す)。検出器を読み込む前は、これを表示に使う。
 * 読み込んだあとで版が変わっていたら、新しい版を裏で準備する (checkModel)。
 */
async function loadModelInfo() {
  const info = await fetchModelInfo(MODEL_INFO_URL);
  if (!detectorReady) modelInfo = info;
  else if (modelKey(info) !== modelKey(nextDetector?.info ?? modelInfo)) checkModel(info);
  return info;
}

/** 例外の説明 (ONNX Runtime は、message のない例外を投げることがある)。 */
const errorMessage = (e) => (e instanceof Error && e.message) || String(e);

/** 新しい版を確かめる頃か (監視中に MODEL_CHECK_SEC ごと)。 */
const modelCheckDue = () => modelCheckedAt === null || performance.now() - modelCheckedAt >= MODEL_CHECK_SEC * 1000;

/**
 * 新しい版のモデルがないかを確かめる (監視を始めるとき・監視中に MODEL_CHECK_SEC ごと。#40)。
 * このスマホの中で検出しているときは vendor/model.json を取り直し、版が変わっていたら新しい版の検出器を
 * 裏で準備する。差し替えは次の推論の前 (getDetector) に行い、推論の途中のモデルは替えない。
 * 準備に失敗したら、今の版で検出を続ける (次に確かめるときに、もう一度試す)。
 * サーバーで検出しているときは /api/health を取り直し、表示するサーバーのモデルを新しくする。
 * fetched: 取り直した model.json (loadModelInfo が読んだもの)。
 */
function checkModel(fetched = null) {
  if (modelCheck) return modelCheck;
  modelCheckedAt = performance.now();
  const browser = fetched !== null || watchPlace() !== "server";
  modelCheck = (browser ? checkBrowserModel(fetched) : checkServerModel()).finally(() => {
    modelCheck = null;
    showModel();
    renderDetails();
  });
  return modelCheck;
}

async function checkBrowserModel(fetched) {
  // 読み込む前・読み込みの途中は、確かめない (読み込むときに、最新の model.json を読む)
  if (!detectorReady || !detectorPromise) return;
  const gen = detectorGen;
  let info = fetched;
  try {
    info ??= await fetchModelInfo(MODEL_INFO_URL);
  } catch (e) {
    diag.modelCheck = modelCheckText("unreachable", { error: errorMessage(e) });
    return;
  }
  if (gen !== detectorGen) return;
  if (modelKey(info) === modelKey(nextDetector?.info ?? modelInfo)) {
    if (!nextDetector) diag.modelCheck = modelCheckText("latest");
    return;
  }
  diag.modelCheck = modelCheckText("preparing", { info });
  renderDetails();
  let det = null;
  try {
    // 今の版で検出を続けながら準備する (状態の欄は変えない)。1 回試しに推論してから、差し替える候補にする
    // (入力の大きさが固定のモデルなどは、推論のときに初めて失敗する。差し替えてからでは、今の版に戻れない)
    det = await BrowserDetector.create({
      infoUrl: MODEL_INFO_URL, info, token: settings.token, backend: settings.backend,
    });
    if (gen !== detectorGen) throw new DetectorReleasedError(); // 待つ間に実行環境を変えた
    // 試しの推論は、今の版の推論の合間に行う (2 つのセッションの推論は、同時に行えない)
    const using = await detectorPromise;
    await using.exclusive(() => det.check());
  } catch (e) {
    det?.release().catch(() => {});
    diag.modelCheck = modelCheckText("failed", { error: errorMessage(e) });
    return;
  }
  if (gen !== detectorGen) { // 待つ間に実行環境を変えた (作り直すので、この検出器は使わない)
    det.release().catch(() => {});
    diag.modelCheck = null;
    return;
  }
  nextDetector?.release().catch(() => {});
  nextDetector = det;
  diag.modelCheck = modelCheckText("ready", { info });
}

async function checkServerModel() {
  try {
    const res = await fetch("api/health", { cache: "no-store" });
    if (!res.ok) throw new Error(`api/health が ${res.status}`);
    const health = await res.json();
    serverModel = health.model ?? null;
    serverTargets = new Set(health.target_classes ?? []);
    diag.modelCheck = modelCheckText("server");
  } catch (e) {
    diag.modelCheck = modelCheckText("unreachable", { error: errorMessage(e) });
  }
}

/**
 * 検出サーバーがあるかを確かめて serverless・serverDown を決める (読み込み時と、監視・画像の検出を始めるたび)。
 * 一度つながらなかっただけで、そのあとずっとブラウザ内の検出 (LINE / FCM に通知しない) に
 * ならないように、毎回確かめ直す。
 * api/health が 404 か HTML (静的ホスティング。公開版は 404) ならサーバーのないページ、それ以外 (応答がない・5xx。
 * Cloudflare Tunnel の先のサーバーが止まっていると 502 / 530) なら、サーバーにつながらないとみなす。
 * 戻り値: { health } サーバーあり / { model } サーバーなし・モデルあり / { error } どちらもない
 */
async function probeServer() {
  let down = null; // つながらない理由 (null はサーバーのないページ)
  try {
    const res = await fetch("api/health", { cache: "no-store" });
    if (res.ok) {
      const health = await res.json(); // 静的ホスティングが HTML を返したときはここで失敗する
      serverless = false;
      serverDown = false;
      serverTargets = new Set(health.target_classes ?? []);
      serverModel = health.model ?? null;
      diag.server = "つながっています";
      return { health };
    }
    if (res.status !== 404) down = `api/health が ${res.status}`;
  } catch (e) {
    if (!(e instanceof SyntaxError)) down = `api/health: ${e.message}`;
  }
  serverDown = down !== null;
  diag.server = down ? `つながりません (${down})` : "なし (api/health が 404 か HTML。静的ホスティング)";
  try {
    const model = await loadModelInfo();
    serverless = true;
    return { model };
  } catch (e) {
    serverless = false;
    return { error: e };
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

/**
 * 設定で選んだ音とバイブを 1 回鳴らす (alarm が、見えている間くり返し呼ぶ)。
 * 鳴らせなくても検出は続ける。戻り値は、鳴っている長さと、途中で止める手段。
 */
async function ringOnce() {
  navigator.vibrate?.(VIBRATION);
  let sound = { duration: 0, stop() {} };
  try {
    sound = await playAlert(audioCtx, settings.sound);
  } catch (e) {
    if (!soundError) $("last").textContent += ` (音を鳴らせません: ${e.message})`;
    soundError = true;
  }
  return {
    duration: Math.max(sound.duration, VIBRATION_SEC),
    stop() {
      sound.stop();
      navigator.vibrate?.(0);
    },
  };
}

/** 監視・選んだ動画を始めるときに、鳴らす・止めるの判定を作り直す。clock は見えなくなったかを数える時計。 */
function newAlarm(clock) {
  alarm?.reset();
  soundError = false;
  alarm = new Alarm({
    clearSec: clearSecFor(settings.interval), ring: ringOnce, onChange: showAlarm, ...(clock && { clock }),
  });
}

/** 鳴らす・止めるをやめる (監視を止めたとき・動画が終わったとき)。遅れて届いた結果でも、もう鳴らさない。 */
function endAlarm() {
  alarm?.reset();
  alarm = null;
}

/**
 * 監視中・選んだ動画の 1 コマの結果で、鳴らす・止めるを決める (選んだ画像では呼ばない)。
 * サーバーで検出しているときも、LINE / FCM の通知 (r.notified) とは切り離し、対象のクラスが見えているかで決める。
 * 鳴らし始めたら、そのクラスを r.rang に入れる (表示に使う)。at はそのコマの時刻 (選んだ動画の再生位置)。
 */
function feedAlarm(r, targets, at) {
  r.rang = [];
  if (!alarm) return;
  alarm.clearSec = clearSecFor(settings.interval);
  const labels = targetLabels(r, targets);
  const before = alarm.state;
  if (alarm.update(labels.length > 0, at) === RINGING && before !== RINGING) r.rang = labels;
}

/** 鳴っている間だけ、大きな「音を止める」ボタンを出し、映像の枠を赤くする。 */
function showAlarm(state) {
  const ringing = state === RINGING;
  stopAlarmBtn.textContent = stopAlarmText(settings.sound);
  stopAlarmBtn.hidden = !ringing;
  stage.classList.toggle("alarm", ringing);
}

// 止めたあとは、同じフンが見え続けている間は鳴らさない (見えなくなってから見つけたら、また鳴らす)
stopAlarmBtn.addEventListener("click", () => {
  if (alarm?.silence() !== SILENCED) return;
  const last = $("last");
  last.textContent = silencedText({ fileVideo, videoTime: video.currentTime });
  last.className = "";
});

// ---------- 設定 (値の正規化・読み込み・保存は settings.js) ----------

$("settingsBtn").addEventListener("click", () => {
  for (const [k, v] of Object.entries(settings)) {
    if (settingsForm.elements[k]) settingsForm.elements[k].value = v;
  }
  showSourceState();
  settingsDialog.showModal();
  checkCameras(); // サーバーにつないだカメラがあるかを確かめ直す (分かったら選べるようにする)
});

/** 「見張る場所」で「サーバー」を選んでいても、サーバーがなくてこのスマホの中で見張るときは、そう書き添える。 */
function showPlaceHint() {
  const hint = $("placeHint");
  const f = settingsForm.elements;
  hint.textContent = f.source.value !== "server" && f.place.value === "server" && serverless ? placeHintText(place()) : "";
  hint.hidden = !hint.textContent;
}
settingsForm.elements.place.addEventListener("change", showPlaceHint);

/**
 * 設定の「映像」。サーバーにつないだカメラは、サーバーにカメラがあるとき (api/cameras) だけ選べる。
 * 選んでいるときは、このスマホの中で見張るので、「見張る場所」と「カメラ」(前面・背面) は使わない。
 */
function showSourceState() {
  const status = cameraCheck?.status ?? null;
  serverSourceOption.disabled = status !== "ok"; // 選んで保存していたときは、選んだまま理由を出す
  const hint = $("sourceHint");
  hint.textContent = sourceHintText(status, sourceSelect.value);
  hint.hidden = !hint.textContent;
  const relay = sourceSelect.value === "server";
  settingsForm.elements.place.disabled = relay;
  settingsForm.elements.facing.disabled = relay;
  showPlaceHint();
}
sourceSelect.addEventListener("change", showSourceState);
// トークンを入れたら、そのトークンでサーバーにつないだカメラがあるかを確かめる (保存する前に選べるように)
settingsForm.elements.token.addEventListener("change", () => checkCameras(settingsForm.elements.token.value.trim()));

/**
 * サーバーにつないだカメラがあるかを確かめる (設定を開いたとき・トークンを入れたとき・止まっているときの表示・
 * 監視を始めるとき)。待つ間に次の確認を始めていたら、古い結果では表示を変えない。
 */
async function checkCameras(token = settings.token) {
  const id = ++cameraCheckId;
  const check = await fetchCameras(token);
  if (id === cameraCheckId) {
    cameraCheck = check;
    if (settingsDialog.open) showSourceState();
  }
  return check;
}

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
  const previous = settings;
  settings = settingsFromForm(settingsForm.elements, settings);
  saveSettings(settings);
  // 選んだ動画を流している間は止めない (送信間隔・画像の大きさは、次のコマから新しい設定を使う)。
  // 止めて start() し直すと、動画ではなくカメラが起動してしまう
  const wasRunning = (running || starting) && !fileVideo;
  // 何もしていない (監視・選んだ画像や動画の結果を出していない) なら、止まっているときの表示を出し直す
  // (見張る場所やトークンを変えたとき)
  const idle = !running && !starting && !fileVideo && !showingStill;
  // 動画を流したまま、見張る場所をサーバーへ変えたときは、サーバーがあるかを確かめ直す。
  // 「このスマホ」で始めたときは確かめていないので、サーバーがない (静的ホスティング) のに
  // 送り続けてしまう。ないと分かれば、ブラウザの中での検出を続ける
  if (fileVideo && (running || starting) && settings.place === "server" && previous.place !== "server") {
    await probeServer();
  }
  if (wasRunning) await stop();
  // 実行環境を変えたときだけ作り直す (送信間隔などを変えただけなら、モデルを読み直さない)
  if (settings.backend !== previous.backend) await releaseDetector();
  if (wasRunning) await start(); // 設定を反映して再起動
  else if (idle) await showIdle();
});

// ---------- 状態表示 ----------

function setState(text, kind = "idle") {
  $("state").textContent = text;
  $("dot").className = `dot ${kind}`;
  showModel();
  renderDetails();
}

/**
 * 状態の欄の「使っている AI」(#43 の 2)。サーバーで検出するときはサーバーのモデル (/api/health)、
 * このスマホの中で検出するときは vendor/model.json。新しい版に差し替えたら、ここも変わる。
 */
function showModel() {
  const where = showingStill || fileVideo ? place() : watchPlace();
  $("model").textContent = modelLineText(where === "server" ? serverModel : modelInfo);
}

/** エラーを出す。モデルがないときは一般向けの文を出し、置き方 (開発者向け) は「詳しく」に出す。 */
function showError(e) {
  diag.error = e.detail ?? e.message;
  if (e instanceof ModelMissingError) {
    diag.note = MODEL_MISSING_NOTE;
    setState(MODEL_MISSING_TEXT, "error");
  } else if (e instanceof ModelTokenError) {
    // サーバーが、一覧ファイルにない手元のモデルを使っている (トークンなしでは配らない)
    diag.note = MODEL_TOKEN_NOTE;
    setState(e.hasToken ? TOKEN_WRONG_TEXT : TOKEN_NEEDED_TEXT, "error");
  } else {
    setState(`エラー: ${e.message}`, "error");
  }
}

/** 結果の行に「見つけるもの」を出す (開いたとき・監視を止めたとき・選んだ画像の検出)。 */
function showTargets(info) {
  if (info) targetsLine = targetsText(info);
  $("result").textContent = targetsLine;
}

/** 「詳しく」を開いているときだけ、技術的な情報 (format.js の detailRows) を書き直す。 */
function renderDetails() {
  if (!detailsBox.open) return;
  const list = $("detailList");
  list.textContent = "";
  // 選んだ画像・動画は、映像の設定によらず、見張る場所の設定で検出する
  const where = showingStill || fileVideo ? place() : watchPlace();
  const rows = detailRows({ ...diag, place: where, transport: settings.transport, model: modelInfo, serverModel });
  for (const [key, value] of rows) {
    const dt = document.createElement("dt");
    dt.textContent = key;
    const dd = document.createElement("dd");
    dd.textContent = value; // サーバーのエラーの文が入るので、HTML としては扱わない
    list.append(dt, dd);
  }
}

// 「詳しく」を開いているかは、端末に覚えておく (settings.js)
detailsBox.open = settings.showDetails;
detailsBox.addEventListener("toggle", () => {
  if (settings.showDetails !== detailsBox.open) {
    settings = { ...settings, showDetails: detailsBox.open };
    saveSettings(settings);
  }
  renderDetails();
});

function showResult(r, elapsedMs) {
  lastResult = r;
  lastResultAt = performance.now();
  diag.result = { ...r, elapsedMs };
  if (showingStill) showTargets();
  else $("result").textContent = resultText(r.detections, { fileVideo, videoTime: r.videoTime });
  // 音とバイブは alarm が鳴らす (見えている間、鳴らし続ける)。ここでは文だけ出す
  const last = $("last");
  if (r.notified.length) {
    last.textContent = alertText(r, { fileVideo });
    last.className = "alert";
  } else if (r.rang?.length) {
    last.textContent = foundText(r.rang, { fileVideo, videoTime: r.videoTime });
    last.className = "alert";
  }
  drawOverlay();
  renderDetails();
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
  // カメラの古い結果は消す (送信間隔の 2.5 倍を過ぎたら)。選んだ画像の結果は残す。
  // サーバーにつないだカメラのコマも残す (コマと結果を一緒に替えるので、出しているコマを検出した結果。ずれない)
  if (!showingStill && frameView.hidden && performance.now() - lastResultAt > settings.interval * 2500) return;

  // 位置と倍率の計算は geometry.js (video / img は object-fit: contain)
  const t = overlayTransform(w, h, mw, mh, r.width);
  if (r.grid && r.grid.cols * r.grid.rows > 1) drawTileGuides(ctx, r, t);
  ctx.lineWidth = 3;
  ctx.font = "bold 15px system-ui, sans-serif";
  for (const d of r.detections) {
    const box = boxToScreen(d.box, t);
    const color = r.notified.includes(d.label) ? "#ff5a4e" : "#e8a33d";
    ctx.strokeStyle = color;
    ctx.strokeRect(box.x, box.y, box.w, box.h);
    const label = boxLabel(d);
    const pos = labelPosition(box.x, box.y, ctx.measureText(label).width, w);
    ctx.fillStyle = color;
    ctx.fillRect(pos.x, pos.y, pos.w, 22);
    ctx.fillStyle = "#1a1411";
    ctx.fillText(label, pos.x + 5, pos.y + 16);
  }
}

/**
 * タイルに分けて検出したことが分かるように、隣り合うタイルが重なる帯と境目の点線、左下に分け方を描く。
 * 線は、明るい床でも暗い床でも見えるように、暗い線の上に白い点線を重ねる。
 */
function drawTileGuides(ctx, r, t) {
  ctx.save();
  for (const { vertical, box } of tileSeams(r.grid.windows, r.grid.cols, r.width, r.height)) {
    const s = boxToScreen(box, t);
    ctx.fillStyle = "rgba(255, 255, 255, 0.12)";
    ctx.fillRect(s.x, s.y, s.w, s.h);
    ctx.beginPath();
    if (vertical) {
      ctx.moveTo(s.x + s.w / 2, s.y);
      ctx.lineTo(s.x + s.w / 2, s.y + s.h);
    } else {
      ctx.moveTo(s.x, s.y + s.h / 2);
      ctx.lineTo(s.x + s.w, s.y + s.h / 2);
    }
    ctx.setLineDash([]);
    ctx.lineWidth = 3;
    ctx.strokeStyle = "rgba(0, 0, 0, 0.35)";
    ctx.stroke();
    ctx.setLineDash([6, 4]);
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = "rgba(255, 255, 255, 0.85)";
    ctx.stroke();
  }
  const area = boxToScreen([0, 0, r.width, r.height], t); // 映像が表示されている範囲
  const text = tileText(r.grid);
  ctx.font = "bold 13px system-ui, sans-serif";
  const x = area.x + 6;
  const y = area.y + area.h - 26;
  ctx.fillStyle = "rgba(0, 0, 0, 0.6)";
  ctx.fillRect(x, y, ctx.measureText(text).width + 12, 20);
  ctx.fillStyle = "#fff";
  ctx.fillText(text, x + 6, y + 14);
  ctx.restore();
}

window.addEventListener("resize", drawOverlay);

function mediaSize() {
  if (showingStill) return [still.naturalWidth, still.naturalHeight];
  if (!frameView.hidden) return [frameView.width, frameView.height];
  return [video.videoWidth, video.videoHeight];
}

// ---------- キャプチャと送信 ----------

/**
 * 映像・画像を JPEG にする。長辺の決め方と、作り直すときの縮め方は geometry.js
 * (選んだ画像 (still) と選んだ動画はファイルとして、それ以外はカメラとして扱う)。
 * サーバーが受け取れない大きさになったら、縮めて作り直す。
 */
async function captureJpeg(source = video, sw = video.videoWidth, sh = video.videoHeight) {
  const fromFile = source === still || fileVideo;
  let side = captureLongSide(settings.maxSide, fromFile, Math.max(sw, sh));
  for (;;) {
    [captureCanvas.width, captureCanvas.height] = scaledSize(sw, sh, side);
    captureCanvas.getContext("2d").drawImage(source, 0, 0, captureCanvas.width, captureCanvas.height);
    const blob = await new Promise((resolve) => captureCanvas.toBlob(resolve, "image/jpeg", 0.85));
    const next = blob && nextCaptureSide(side, blob.size);
    if (!next) return blob;
    side = next;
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
  let res;
  try {
    res = await fetch("api/detect", { method: "POST", body, headers });
  } catch (e) {
    // 状態の欄には一般向けの文を出し、元のエラー (「Failed to fetch」など) は「詳しく」に出す
    throw Object.assign(new Error(SERVER_LOST_TEXT), { detail: `api/detect: ${e.message}` });
  }
  if (res.status === 401) throw new Error(TOKEN_WRONG_TEXT);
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
    setState(CONNECTING_TEXT, "busy"); // 認証を待っている
  };
  sock.onmessage = (ev) => {
    if (!current()) return;
    const r = JSON.parse(ev.data);
    if (r.ready) { wsReady = true; wsRetry = 0; setState(watchingText("server"), "ok"); return; }
    inFlight = false;
    if (r.error) { showError(new Error(r.error)); return; }
    setState(watchingText("server"), "ok");
    feedAlarm(r, serverTargets);
    showResult(r, performance.now() - wsSentAt);
  };
  sock.onclose = (ev) => {
    if (!current()) return;
    inFlight = false;
    wsReady = false;
    if (!running) return;
    if (ev.code === 1008) { setState(TOKEN_WRONG_TEXT, "error"); return; }
    // 指数バックオフで再接続 (最大 30 秒)
    const wait = Math.min(30000, 1000 * 2 ** wsRetry++);
    setState(reconnectingText(Math.round(wait / 1000)), "error");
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
  // 新しい版のモデルを確かめる (裏で行い、検出は待たない。選んだ動画の途中では替えない)
  if (!fileVideo && modelCheckDue()) checkModel();
  if (relayFrom) {
    if (!inFlight) await detectServerFrame();
    return;
  }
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
      const r = await det.detect(video, video.videoWidth, video.videoHeight, tileOptions(settings.tiles));
      if (!current()) return;
      Object.assign(r, { local: true, backend: backendName(det.backend) });
      if (fileVideo) {
        judgeVideoFrame(r, at, det.targets);
      } else {
        feedAlarm(r, det.targets);
        r.notified = r.rang; // ブラウザ内検出は LINE / FCM に通知しない。鳴らし始めたことを「検出」として出す
      }
      setState(fileVideo ? fileVideoState() : watchingText(place()), "ok");
      showResult(r, r.inference_ms);
    } catch (e) {
      // 解放した検出器 (実行環境を変えた) だったら、次の間隔で新しい検出器を使う
      if (current() && !(e instanceof DetectorReleasedError)) showError(e);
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
      judgeVideoFrame(result, at, serverTargets);
      setState(fileVideoState(), "ok");
      showResult(result, elapsedMs);
    } catch (e) {
      if (current()) showError(e);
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
      // 送っている間も、状態の文は変えない (送るたびに文の長さが変わり、画面が上下に揺れないように)
      const { result, elapsedMs } = await sendHttp(blob);
      if (!current()) return;
      setState(watchingText("server"), "ok");
      feedAlarm(result, serverTargets);
      showResult(result, elapsedMs);
      inFlight = false;
    }
  } catch (e) {
    if (!current()) return;
    inFlight = false;
    showError(e);
  }
}

// ---------- サーバーにつないだカメラ (設定の「映像」。#44) ----------

/**
 * サーバーにつないだカメラの最新のコマを受け取って画面に出し、このスマホの中で検出する。
 * 前と同じ番号のコマなら検出しない (同じ 1 コマを何度も検出して「続けて見つけた」と数えないため)。
 * 受け取れないとき (カメラにつないでいるところ・映像が届かない・サーバーにつながらない) は、状態の欄に出して、
 * 次の間隔で取り直す。
 * 画面のコマは、検出が終わってから結果と一緒に替える (前のコマの枠が、新しいコマに重ならないように)。
 */
async function detectServerFrame() {
  const id = startId;
  const current = () => running && id === startId;
  inFlight = true;
  let frame = null;
  let shown = false; // 受け取ったコマを画面に出したか
  try {
    const got = await fetchFrame(relayFrom, { token: settings.token, lastSeq });
    frame = got.frame ?? null;
    if (!current()) return;
    startingSince = null;
    diag.frame = { seq: got.seq, age: got.age, same: got.same };
    if (got.same) {
      renderDetails();
      return;
    }
    lastSeq = got.seq;
    // 結果がまだないとき (始めた直後・AI の準備中) は、検出を待たずにコマを出す (重なる枠がない)。
    // 結果があるときは、検出が終わってから結果と一緒に替える。推論の間に画面が描き直されても
    // (WebGPU は GPU を待つ間に描き直す)、前のコマの枠が新しいコマに重ならないように
    if (!lastResult) {
      showFrame(frame);
      shown = true;
    }
    const det = await getDetector();
    if (!current()) return;
    const r = await det.detect(frame.image, frame.width, frame.height, tileOptions(settings.tiles));
    if (!current()) return;
    Object.assign(r, { local: true, backend: backendName(det.backend) });
    feedAlarm(r, det.targets);
    r.notified = r.rang; // ブラウザ内検出は LINE / FCM に通知しない。鳴らし始めたことを「検出」として出す
    setState(watchingText("relay"), "ok");
    if (!shown) showFrame(frame);
    showResult(r, r.inference_ms); // 枠を描き直す (コマと同じ処理の中なので、食い違った画面は出ない)
  } catch (e) {
    if (!current()) return;
    if (e instanceof FrameError) {
      // つないでいるところ (つないだ直後のふつうのこと) が長く続いたら、映像が届かないものとして知らせる
      if (e.kind === "starting") startingSince ??= performance.now();
      else startingSince = null;
      const waited = startingSince === null ? 0 : (performance.now() - startingSince) / 1000;
      const kind = waitedKind(e.kind, waited);
      if (kind !== "starting") {
        diag.error = kind === e.kind ? e.detail : `${e.detail} (${Math.round(waited)} 秒待っても届きません)`;
      }
      setState(frameErrorText(kind), kind === "starting" ? "busy" : "error");
    } else {
      // 検出できなかったコマは、前の結果の枠を消してから出す (サーバーのコマの枠は時間では消さないので、
      // 残すと、次に検出できるまで、新しいコマに前の枠が重なったままになる)
      if (frame) {
        lastResult = null;
        if (!shown) showFrame(frame);
        drawOverlay();
      }
      if (!(e instanceof DetectorReleasedError)) showError(e); // モデルがないとき・推論に失敗したときなど
    }
  } finally {
    frame?.close(); // 4K のコマで約 33MB。表示は frameView に写してある
    if (id === startId) inFlight = false;
  }
}

/** 受け取ったコマを画面に出す (元の大きさの canvas を、object-fit: contain で縮めて見せる)。 */
function showFrame({ image, width, height }) {
  if (frameView.width !== width || frameView.height !== height) {
    frameView.width = width;
    frameView.height = height;
  }
  frameView.getContext("2d").drawImage(image, 0, 0, width, height);
  frameView.hidden = false;
}

function hideFrame() {
  frameView.hidden = true;
  frameView.width = 0; // コマの分のメモリを手放す
  frameView.height = 0;
}

/**
 * サーバーにつないだカメラの映像で監視を始める。カメラの許可 (getUserMedia) は求めない。
 * サーバーにカメラがあるかを確かめてから始め、コマは tick が検出の間隔ごとに受け取る。
 */
async function startRelay(cancelled) {
  starting = true;
  toggleBtn.textContent = "起動を中止";
  setState(RELAY_CHECKING_TEXT, "busy");
  const check = await checkCameras();
  if (cancelled()) return;
  diag.server = check.detail;
  if (check.status !== "ok") {
    starting = false;
    toggleBtn.textContent = "監視を開始";
    setState(relayUnavailableText(check.status), "error");
    return;
  }
  relayFrom = framePath(check.cameras[0]);
  lastSeq = null;
  startingSince = null;
  diag.result = null;
  diag.error = null;
  diag.frame = null;
  starting = false;
  running = true;
  stage.classList.add("running");
  toggleBtn.textContent = "監視を停止";
  requestWakeLock();
  newAlarm();
  // 最初の 1 コマは、サーバーがカメラにつなぐまで待つ (つないだ直後は 503 で、次の間隔で取り直す)
  setState(detectorReady ? frameErrorText("starting") : PREPARING_TEXT, "busy");
  if (detectorReady) checkModel(); // 前に読み込んだモデルなら、新しい版がないか確かめる
  tick();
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
 * 鳴らす・止めるも、カメラと同じ判定を、再生位置を時計にして行う (targets は対象のクラス)。
 */
function judgeVideoFrame(r, at, targets) {
  r.videoTime = at;
  r.notified = videoGate.update(r.detections.map((d) => d.label), at);
  feedAlarm(r, targets, at);
  videoStats.frames += 1;
  if (r.detections.length) videoStats.detected += 1;
  if (r.notified.length) {
    videoStats.notified += 1;
    videoStats.firstNotifiedAt ??= at;
  }
}

// 選んだ動画が終わったら、最後のコマの結果を待つ間も、すぐ音を止める。判定の時計 (再生位置) が止まるので、
// 待っても「見えなくなった」にならないため。遅れて届いた結果でも、もう鳴らさない
video.addEventListener("ended", () => {
  if (fileVideo) endAlarm();
});

function fileVideoState() {
  return fileVideoStateText(video.currentTime, video.duration, videoStats);
}

/** 動画の終わり。最後のコマは表示したまま、結果をまとめて出す。 */
function finishFileVideo() {
  running = false;
  clearTimeout(timer);
  inFlight = false;
  endAlarm(); // 動画が終わったら、音も止める
  stage.classList.remove("running");
  toggleBtn.textContent = "監視を開始";
  setState(finishText(videoStats), videoStats.detected ? "ok" : "idle");
}

async function startFileVideo(file) {
  if (running || starting) await stop();
  const id = ++startId; // 待つ間に別の操作をしたら、この続きはやめる
  const current = () => id === startId;
  hideStill();
  clearFileVideo();
  // 新しい版を準備してあれば、動画を始める前に替える (動画の途中では替えない。getDetector)
  if (nextDetector) swapDetector();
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
    if (settings.place === "server") await probeServer();
    if (!current()) return;
    if (useBrowser()) await getDetector();
  } catch (e) {
    if (current()) {
      fail("");
      showError(e); // モデルがないときは、一般向けの文 (置き方は「詳しく」)
    }
    return;
  }
  if (!current()) return;
  // サーバーの既定 (MIN_CONSECUTIVE_HITS=1、COOLDOWN_SEC=600) と同じ数え方を、動画の再生位置で行う
  // (時刻は、コマごとに judgeVideoFrame が、撮った時点の再生位置を渡す)
  videoGate = new Gate({ minHits: MIN_HITS, cooldownSec: 600 });
  videoStats = { frames: 0, detected: 0, notified: 0, firstNotifiedAt: null };
  newAlarm(() => video.currentTime);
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
    if (settings.place === "server") await probeServer();
    if (!current()) return;
    let r;
    let elapsedMs;
    if (useBrowser()) {
      const det = await getDetector();
      if (!current()) return;
      setState("検出中…", "busy");
      r = await det.detect(still, still.naturalWidth, still.naturalHeight, tileOptions(settings.tiles));
      Object.assign(r, { local: true, backend: backendName(det.backend) });
      elapsedMs = r.inference_ms;
    } else {
      ({ result: r, elapsedMs } = await sendHttp(
        await captureJpeg(still, still.naturalWidth, still.naturalHeight), { notify: false },
      ));
    }
    if (!current()) return;
    showResult(r, elapsedMs);
    setState(imageResultText(r.detections), r.detections.length ? "ok" : "idle");
    $("last").textContent = "";
  } catch (e) {
    if (current()) showError(e);
  }
});

async function start() {
  if (running || starting) return; // 起動は 1 つだけ (起動中のボタンは「起動を中止」)
  ensureAudio(); // ボタンを押した直後に用意する (カメラの許可を待ったあとだと、鳴らせない端末がある)
  const id = ++startId;
  const cancelled = () => id !== startId; // 起動の途中で stop() が呼ばれた
  hideStill();
  clearFileVideo(); // 選んだ動画の最後のコマが残っていれば片付ける
  if (settings.source === "server") {
    await startRelay(cancelled);
    return;
  }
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
  // サーバーが戻っていれば、ブラウザ内ではなくサーバーで検出する (LINE / FCM に通知できる)。
  // サーバーのモデル (/api/health) も、ここで確かめ直す
  if (settings.place === "server" && (await probeServer()).health) modelCheckedAt = performance.now();
  if (cancelled()) return;
  diag.result = null;
  diag.error = null;
  starting = false;
  running = true;
  stage.classList.add("running");
  toggleBtn.textContent = "監視を停止";
  requestWakeLock();
  newAlarm();
  if (useBrowser()) {
    // 初回は、モデルと ONNX Runtime Web の読み込みがある (読み込んだあとは、最初の結果で「見張っています」になる)
    setState(detectorReady ? watchingText(place()) : PREPARING_TEXT, "busy");
    if (detectorReady) checkModel(); // 前に読み込んだモデルなら、新しい版がないか確かめる
  } else if (settings.transport === "ws") {
    setState(CONNECTING_TEXT, "busy");
    wsRetry = 0;
    connectWs();
  } else {
    setState(watchingText("server"), "ok");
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
  endAlarm(); // 監視を止めたら、音も止める
  const sock = ws;
  ws = null; // 先に外しておくと、閉じたときのイベントは古いソケットのものとして無視される
  sock?.close();
  stream?.getTracks().forEach((t) => t.stop());
  stream = null;
  video.srcObject = null;
  clearFileVideo();
  relayFrom = null;
  lastSeq = null;
  hideFrame();
  // 解放は待たない (待つ間に次の start() が割り込んで、停止の表示と食い違わないように)
  wakeLock?.release().catch(() => {});
  wakeLock = null;
  lastResult = null;
  drawOverlay();
  stage.classList.remove("running");
  toggleBtn.textContent = "監視を開始";
  showTargets();
  $("placeholder").textContent = placeholderText(settings.source);
  setState(idleText(watchPlace()));
}

toggleBtn.addEventListener("click", () => (running || starting ? stop() : start()));

// ---------- PWA ----------

if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("sw.js").catch(() => {});
}

/**
 * 止まっているときの状態の欄 (開いたとき・止まっているときに設定を変えたとき)。サーバーとモデルがあるかを
 * 確かめて、開始したらどこで見張るかと、見つけるものを出す。
 */
async function showIdle() {
  const id = startId;
  $("placeholder").textContent = placeholderText(settings.source);
  if (settings.source === "server") {
    await showIdleRelay(id);
    return;
  }
  let found;
  if (settings.place === "phone") {
    // このスマホで見張る設定なら、サーバーは要らない
    try {
      found = { model: await loadModelInfo() };
    } catch (e) {
      found = { error: e };
    }
  } else {
    found = await probeServer();
  }
  if (id !== startId || running || starting) return; // 待つ間に監視・画像の検出を始めた
  const { health, model, error } = found;
  if (health) {
    showTargets(health);
    if (health.auth_required && !settings.token) setState(TOKEN_NEEDED_TEXT, "error");
    else setState(idleText("server"));
  } else if (model) {
    showTargets(model);
    setState(idleText(place()));
  } else if (settings.place === "server" && serverDown) {
    diag.error = error.message;
    if (error instanceof ModelMissingError) diag.note = MODEL_MISSING_NOTE;
    setState(SERVER_LOST_TEXT, "error");
  } else {
    showError(error); // モデルがない (静的ホスティングに vendor/ を置いていない) など
  }
}

/**
 * 止まっているときの状態 (映像がサーバーにつないだカメラのとき)。サーバーにカメラがあるかと、
 * 見つけるもの (このスマホの中で検出するので、vendor/model.json) を出す。
 */
async function showIdleRelay(id) {
  const check = await checkCameras();
  let model = null;
  let error = null;
  try {
    model = await loadModelInfo();
  } catch (e) {
    error = e;
  }
  if (id !== startId || running || starting) return; // 待つ間に監視・画像の検出を始めた
  diag.server = check.detail;
  if (check.status !== "ok") {
    setState(relayUnavailableText(check.status), "error");
  } else if (model) {
    showTargets(model);
    setState(idleText("relay"));
  } else {
    showError(error); // モデルがない
  }
}

showIdle();
