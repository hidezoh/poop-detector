// ブラウザの中だけでフンを検出する (サーバー不要)。
// ONNX Runtime Web で poop.onnx を動かす。WebGPU が使えれば GPU、なければ WebAssembly (CPU)。
// 前処理 (letterbox)・後処理 (しきい値・NMS)・タイル分割 (tile_windows・TiledDetector) は
// src/poopcam/detector.py と同じ手順。変えたら tests/web/make_parity_fixture.py で固定データを作り直す。
//
// 準備: python scripts/prepare_web.py で web-camera/vendor/ に ONNX Runtime Web とモデルを置く。
// モデルは vendor/model.json の url が指す (版ごとに URL が変わる。#40)。poopcam-server が配るときは、
// サーバーが今使っているモデルを指す。

import { authHeaders } from "./relay.js";

export const INPUT_SIZE = 640;

// ---------- 純粋な関数 (Node でもテストできる) ----------

/** アスペクト比を保って size 四方に収めるときの縮小率と余白。Python の letterbox() と同じ。 */
export function letterboxInfo(w, h, size = INPUT_SIZE) {
  const scale = Math.min(size / h, size / w);
  const newW = Math.round(w * scale);
  const newH = Math.round(h * scale);
  // + 0 は Math.round(-0.1) の -0 を 0 にするため
  const left = Math.round((size - newW) / 2 - 0.1) + 0;
  const top = Math.round((size - newH) / 2 - 0.1) + 0;
  return { scale, newW, newH, left, top };
}

/** RGBA (canvas の ImageData) を、モデルの入力 (1,3,H,W) の Float32 (0〜1) に並べ替える。 */
export function rgbaToTensor(rgba, size = INPUT_SIZE, out = new Float32Array(3 * size * size)) {
  const plane = size * size;
  for (let i = 0, p = 0; i < plane; i++, p += 4) {
    out[i] = rgba[p] / 255;
    out[plane + i] = rgba[p + 1] / 255;
    out[2 * plane + i] = rgba[p + 2] / 255;
  }
  return out;
}

/** Python の round() と同じ丸め (ちょうど .5 は偶数へ。Math.round は 2.5 を 3 にする)。 */
export function pyRound(x) {
  return Math.abs(x % 1) === 0.5 ? 2 * Math.round(x / 2) : Math.round(x);
}

/**
 * width x height を cols x rows のタイルに分ける ([x1, y1, x2, y2] の配列)。detector.py の tile_windows と同じ。
 * 隣り合うタイルは、タイルの大きさの overlap の割合だけ重ねる (境目で切れたフンも、隣のタイルに全体が入る)。
 * 範囲がタイルの数より小さいときも、どのタイルも 1px 以上にする。
 */
export function tileWindows(width, height, cols = 1, rows = 1, overlap = 0.2) {
  if (width < 1 || height < 1) throw new Error(`大きさが 0 の画像はタイルに分けられません: ${width}x${height}`);
  const spans = (total, n) => {
    const size = total / (1 + (n - 1) * (1 - overlap));
    const step = size * (1 - overlap);
    const out = [];
    for (let i = 0; i < n; i++) {
      const start = Math.min(pyRound(i * step), total - 1);
      out.push([start, Math.min(total, Math.max(start + 1, pyRound(i * step + size)))]);
    }
    return out;
  };
  const out = [];
  for (const [y1, y2] of spans(height, rows)) {
    for (const [x1, x2] of spans(width, cols)) out.push([x1, y1, x2, y2]);
  }
  return out;
}

/**
 * 検出に使う範囲 ([x1, y1, x2, y2] の配列)。タイル (tileWindows) に、full なら範囲全体を最後に足す。
 * タイルに分けると、境目で切れた大きなフン (近くで撮ったもの) を見落とすことがあるので、全体も 1 回見る。
 * タイルが 1 枚 (分けない) なら、それが範囲全体なので足さない。detector.py の detect_windows と同じ。
 */
export function detectWindows(width, height, { cols = 1, rows = 1, overlap = 0.2, full = false } = {}) {
  const windows = tileWindows(width, height, cols, rows, overlap);
  if (full && windows.length > 1) windows.push([0, 0, width, height]);
  return windows;
}

// タイルの結果をまとめるとき、確信度の高い枠に、面積のこの割合より多くが含まれる枠は消す
export const CONTAINED_THRESHOLD = 0.7;

/**
 * 確信度の高い順に見て、面積の threshold より多くが、先に残した枠に含まれる枠を消す。
 * タイルの境目で切れた大きなフンは、タイルごとに一部分だけを見つけた小さな枠になる。大きさの違う枠どうしは
 * IoU (nms) が小さく消えないので、小さい方の面積に対する重なりで比べる。detector.py の suppress_contained と同じ。
 */
export function suppressContained(dets, threshold = CONTAINED_THRESHOLD) {
  const area = (b) => (b[2] - b[0]) * (b[3] - b[1]);
  const keep = [];
  for (const d of [...dets].sort((a, b) => b.confidence - a.confidence)) {
    const a = d.box;
    const inside = keep.some(({ box: b }) => {
      const inter = Math.max(0, Math.min(a[2], b[2]) - Math.max(a[0], b[0])) *
        Math.max(0, Math.min(a[3], b[3]) - Math.max(a[1], b[1]));
      return inter / Math.max(Math.min(area(a), area(b)), 1e-9) > threshold;
    });
    if (!inside) keep.push(d);
  }
  return keep;
}

/**
 * タイルごとの検出結果 (perTile[i] の box はタイル windows[i] の中の座標) を、元の画像の座標に戻して
 * まとめる。重なったタイル (と範囲全体) で同じものを 2 回見つけたときは、確信度の高い方だけ残し、
 * 境目で切れて一部分だけを見つけた枠も消す (suppressContained)。detector.py の TiledDetector と同じ手順。
 */
export function mergeTiles(windows, perTile, iou) {
  const found = [];
  windows.forEach(([ox, oy], t) => {
    for (const d of perTile[t]) {
      const [x1, y1, x2, y2] = d.box;
      found.push({ ...d, box: [x1 + ox, y1 + oy, x2 + ox, y2 + oy] });
    }
  });
  const merged = [];
  for (const label of [...new Set(found.map((d) => d.label))].sort()) {
    const same = found.filter((d) => d.label === label);
    const kept = nms(same.map((d) => d.box), same.map((d) => d.confidence), iou).map((k) => same[k]);
    merged.push(...suppressContained(kept));
  }
  return merged.sort((a, b) => b.confidence - a.confidence);
}

/** クラスごとの NMS。boxes は [x1,y1,x2,y2] の配列。残す添字を返す。 */
export function nms(boxes, scores, iouThreshold) {
  const order = scores.map((_, i) => i).sort((a, b) => scores[b] - scores[a]);
  const area = (b) => (b[2] - b[0]) * (b[3] - b[1]);
  const keep = [];
  const dead = new Uint8Array(boxes.length);
  for (const i of order) {
    if (dead[i]) continue;
    keep.push(i);
    for (const j of order) {
      if (dead[j] || j === i) continue;
      const w = Math.min(boxes[i][2], boxes[j][2]) - Math.max(boxes[i][0], boxes[j][0]);
      const h = Math.min(boxes[i][3], boxes[j][3]) - Math.max(boxes[i][1], boxes[j][1]);
      const inter = Math.max(w, 0) * Math.max(h, 0);
      const iou = inter / (area(boxes[i]) + area(boxes[j]) - inter + 1e-9);
      if (iou > iouThreshold) dead[j] = 1;
    }
  }
  return keep;
}

/**
 * YOLOv8 の出力 (1, 4+クラス数, アンカー数) を検出結果にする。
 * data は Float32Array (チャンネルが先: data[c * アンカー数 + i])。
 * 戻り値の box は元画像座標の [x1,y1,x2,y2] (整数)。
 */
export function postprocess(data, numClasses, numAnchors, lb, frameW, frameH, opts) {
  const { names, conf = 0.5, iou = 0.45, targets = null } = opts;
  const boxes = [];
  const scores = [];
  const ids = [];
  for (let i = 0; i < numAnchors; i++) {
    let best = 0;
    let bestScore = -Infinity;
    for (let c = 0; c < numClasses; c++) {
      const s = data[(4 + c) * numAnchors + i];
      if (s > bestScore) { bestScore = s; best = c; }
    }
    if (bestScore < conf) continue;
    if (targets && !targets.has(names[best])) continue;
    const cx = data[i];
    const cy = data[numAnchors + i];
    const w = data[2 * numAnchors + i];
    const h = data[3 * numAnchors + i];
    // letterbox を戻して元画像座標へ、画像の外にはみ出した分は切り落とす
    const clamp = (v, max) => Math.min(Math.max(v, 0), max);
    boxes.push([
      clamp((cx - w / 2 - lb.left) / lb.scale, frameW),
      clamp((cy - h / 2 - lb.top) / lb.scale, frameH),
      clamp((cx + w / 2 - lb.left) / lb.scale, frameW),
      clamp((cy + h / 2 - lb.top) / lb.scale, frameH),
    ]);
    scores.push(bestScore);
    ids.push(best);
  }

  const results = [];
  for (const cid of new Set(ids)) {
    const idx = ids.flatMap((v, k) => (v === cid ? [k] : []));
    for (const k of nms(idx.map((j) => boxes[j]), idx.map((j) => scores[j]), iou)) {
      const j = idx[k];
      results.push({
        label: names[cid],
        confidence: scores[j],
        box: boxes[j].map((v) => Math.trunc(v)),
      });
    }
  }
  return results.sort((a, b) => b.confidence - a.confidence);
}

/**
 * 連続検出 + クールダウンで「知らせるか」を決める (pipeline.py の NotificationGate と同じ考え方)。
 * update() に今回見つかったラベルを渡すと、知らせるラベルが返る。時刻 (秒) は clock() から取るが、
 * 録画のコマのように、判定する時刻が今ではないときは update() に渡す。
 */
export class Gate {
  constructor({ minHits = 2, cooldownSec = 60, clock = () => performance.now() / 1000 } = {}) {
    this.minHits = minHits;
    this.cooldownSec = cooldownSec;
    this.clock = clock;
    this.hits = new Map();
    this.lastFired = new Map();
  }

  update(labels, now = this.clock()) {
    const fired = [];
    for (const label of new Set(labels)) {
      const n = (this.hits.get(label) || 0) + 1;
      this.hits.set(label, n);
      const last = this.lastFired.get(label);
      if (n >= this.minHits && (last === undefined || now - last >= this.cooldownSec)) {
        this.lastFired.set(label, now);
        fired.push(label);
      }
    }
    for (const label of this.hits.keys()) {
      if (!labels.includes(label)) this.hits.set(label, 0); // 途切れたら数え直す
    }
    return fired;
  }
}

// ---------- ブラウザでの推論 ----------

const ORT_DIR = new URL("vendor/ort/", import.meta.url).href;

/** モデル (vendor/model.json とモデル) が置かれていない (scripts/prepare_web.py を実行していない) ときのエラー。 */
export class ModelMissingError extends Error {
  constructor(url, why) {
    super(`${url} がありません (${why})`);
    this.name = "ModelMissingError";
  }
}

/** モデルを取るのにトークンが要る (サーバーが、一覧ファイルにない手元のモデルを使っている) ときのエラー。 */
export class ModelTokenError extends Error {
  constructor(url, hasToken) {
    super(`${url} が 401 (${hasToken ? "トークンが違います" : "トークンが要ります"})`);
    this.name = "ModelTokenError";
    this.hasToken = hasToken;
  }
}

/** 解放した検出器で検出しようとした (新しい版に差し替えた直後など)。新しい検出器でやり直す。 */
export class DetectorReleasedError extends Error {
  constructor() {
    super("この検出器は解放しました");
    this.name = "DetectorReleasedError";
  }
}

/**
 * モデルの情報 (model.json: クラス名・知らせる対象・名前・版・SHA-256・モデルの場所) を読む。
 * 版が変わったことに気づけるように、毎回サーバーに取りに行く (cache: "no-store")。
 * ない (404)・JSON でない (静的ホスティングが、ないファイルの代わりに HTML を返した) ときは ModelMissingError。
 * 通信できないときなどは、そのままのエラー。
 */
export async function fetchModelInfo(url, fetchImpl = globalThis.fetch) {
  const res = await fetchImpl(url, { cache: "no-store" });
  if (res.status === 404) throw new ModelMissingError(url, 404);
  if (!res.ok) throw new Error(`${url} を読めません (${res.status})`);
  try {
    return await res.json();
  } catch {
    throw new ModelMissingError(url, "JSON ではありません");
  }
}

/**
 * model.json の url (model.json の場所からの相対。版ごとに変わる) を、絶対 URL にする。
 * url のない古い model.json は、以前の置き場所 (model.onnx) を指す。
 * ほかのオリジンは読まない (外部から読まない決まり。COEP で読めもしない)。
 */
export function modelUrl(info, infoUrl, base = globalThis.location?.href) {
  const from = new URL(infoUrl, base);
  const url = new URL(typeof info?.url === "string" && info.url ? info.url : "model.onnx", from);
  if (url.origin !== from.origin) throw new Error(`モデルの場所が、ほかのサイトを指しています: ${url.href}`);
  return url;
}

/**
 * 同じモデルか (版が変わっていないか) を見分ける鍵。SHA-256・場所・知らせる対象が同じなら同じとみなす
 * (サーバーの TARGET_CLASSES を変えたときも、作り直す)。
 */
export const modelKey = (info) =>
  JSON.stringify([info?.sha256 ?? null, info?.url ?? null, info?.target_classes ?? null]);

/** バイト列の SHA-256 (16 進)。crypto.subtle がない (http の LAN など、secure context でない) ときは null。 */
export async function sha256Hex(bytes) {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) return null;
  const digest = new Uint8Array(await subtle.digest("SHA-256", bytes));
  return Array.from(digest, (b) => b.toString(16).padStart(2, "0")).join("");
}

/**
 * model.json が指すモデルを取得し、SHA-256 が model.json と同じかを確かめる (組み合わせがずれていたら使わない)。
 * サーバーの手元のモデル (api/ の下) を取るときだけ、トークンを Authorization ヘッダーで送る。
 */
export async function fetchModel(info, infoUrl, { token = "", fetchImpl = globalThis.fetch, base } = {}) {
  const url = modelUrl(info, infoUrl, base);
  const headers = /\/api\//.test(url.pathname) ? authHeaders(token) : {};
  const res = await fetchImpl(url.href, { headers });
  if (res.status === 401) throw new ModelTokenError(url.pathname, Boolean(token));
  if (res.status === 404) throw new ModelMissingError(url.pathname, 404);
  if (!res.ok) throw new Error(`モデルを取得できません (${res.status}): ${url.pathname}`);
  const bytes = new Uint8Array(await res.arrayBuffer());
  if (info?.sha256) {
    const got = await sha256Hex(bytes);
    if (got !== null && got !== info.sha256) {
      throw new Error(`モデルが model.json と違います (SHA-256 ${got.slice(0, 12)}…、model.json は ${info.sha256.slice(0, 12)}…)`);
    }
  }
  return bytes;
}

/** 試しの推論に使う、何も描いていない画像。 */
function blankImage(size = 64) {
  const c = document.createElement("canvas");
  c.width = c.height = size;
  return c;
}

async function pickBackend(preferred) {
  if (preferred === "wasm") return "wasm";
  try {
    if (navigator.gpu && (await navigator.gpu.requestAdapter())) return "webgpu";
  } catch { /* 非対応 */ }
  if (preferred === "webgpu") throw new Error("この端末のブラウザは WebGPU に対応していません");
  return "wasm";
}

export class BrowserDetector {
  /**
   * @param {object} o
   * @param {string} o.infoUrl  model.json の場所 (クラス名・知らせる対象・版・モデルの場所。fetchModelInfo)
   * @param {object} [o.info]   読み込み済みの model.json (新しい版に気づいたとき。なければ infoUrl から読む)
   * @param {string} [o.token]  サーバーの手元のモデル (api/ の下) を取るときのトークン
   * @param {"auto"|"wasm"|"webgpu"} o.backend
   * @param {(text: string) => void} o.onStatus 読み込みの進み具合を知らせる
   */
  static async create({ infoUrl, info = null, token = "", backend = "auto", onStatus = () => {} }) {
    onStatus("モデルの設定を読み込み中…");
    info ??= await fetchModelInfo(infoUrl);

    const kind = await pickBackend(backend);
    onStatus(`ONNX Runtime (${kind === "webgpu" ? "WebGPU" : "WebAssembly"}) を読み込み中…`);
    const ort = await import(kind === "webgpu" ? "./vendor/ort/ort.webgpu.min.mjs" : "./vendor/ort/ort.wasm.min.mjs");
    ort.env.wasm.wasmPaths = ORT_DIR;
    // スレッドを使うには crossOriginIsolated が必要。使えない環境では 1 スレッドで動かす
    ort.env.wasm.numThreads = self.crossOriginIsolated ? Math.min(4, navigator.hardwareConcurrency || 1) : 1;

    onStatus("モデルをダウンロード中…");
    const bytes = await fetchModel(info, infoUrl, { token });

    onStatus("モデルを準備中…");
    let session;
    let used = kind;
    try {
      session = await ort.InferenceSession.create(bytes, {
        executionProviders: [kind],
        graphOptimizationLevel: "all",
      });
    } catch (e) {
      if (kind !== "webgpu" || backend === "webgpu") throw e;
      used = "wasm"; // WebGPU で作れなければ WebAssembly に切り替える
      session = await ort.InferenceSession.create(bytes, { executionProviders: ["wasm"] });
    }
    return new BrowserDetector(ort, session, info, used);
  }

  constructor(ort, session, info, backend) {
    this.ort = ort;
    this.session = session;
    this.info = info; // model.json (画面の「詳しく」に、モデルの名前・版・SHA-256 を出す)
    this.names = info.names;
    this.targets = info.target_classes?.length ? new Set(info.target_classes) : null;
    this.backend = backend;
    this.conf = 0.5;
    this.iou = 0.45;
    this.canvas = document.createElement("canvas");
    this.canvas.width = this.canvas.height = INPUT_SIZE;
    this.ctx = this.canvas.getContext("2d", { willReadFrequently: true });
    this.input = new Float32Array(3 * INPUT_SIZE * INPUT_SIZE);
    this.idle = Promise.resolve(); // 受け付けた推論がすべて終わると解決する
    this.released = false;
  }

  /**
   * source (video / img / canvas) の 1 枚を検出する。box は source の座標。
   * tiles ({ cols, rows, overlap, full }) を渡すと、タイルに分けて 1 枚ずつ推論する (既定は分けない)。
   * full なら、画像全体も 1 回推論する (detectWindows)。
   * 入力のバッファ (this.input) とセッションを共有しているので、推論は受け付けた順に 1 つずつ行う
   * (監視の停止・再開や画像の検出が、実行中の推論と重なっても混ざらないように)。
   */
  detect(source, sw, sh, tiles = {}) {
    if (this.released) return Promise.reject(new DetectorReleasedError());
    return this.exclusive(() => this._detect(source, sw, sh, tiles));
  }

  /**
   * 受け付けた推論が終わってから fn を行い、fn が終わるまで次の推論を始めない (fn が失敗しても、次の推論は行う)。
   * 新しい版の試しの推論 (check) を、今の版の推論と重ねないために使う。ONNX Runtime Web は、2 つのセッションの
   * 推論を同時に行えない (WebGPU では「Session already started」で失敗する)。
   */
  exclusive(fn) {
    const run = this.idle.then(fn);
    this.idle = run.then(() => {}, () => {});
    return run;
  }

  /**
   * 1 回試しに推論する (失敗したら例外)。入力の大きさが固定のモデル (例: 320) などは、セッションは作れても、
   * 推論のときに初めて失敗する。新しい版に差し替える前に確かめる (サーバーの model_update.try_inference と同じ)。
   */
  async check(source = blankImage()) {
    await this.detect(source, source.width, source.height);
  }

  /**
   * セッションが持つ WebAssembly / GPU のメモリを解放する。受け付けた推論は終わるまで待つ。
   * 呼んだあとの detect() は DetectorReleasedError で失敗するので、新しい BrowserDetector を使うこと。
   */
  async release() {
    if (this.released) return;
    this.released = true; // 先に印を付ける (解放を待つ間に、新しい推論を受け付けない)
    await this.idle;
    await this.session.release();
  }

  /**
   * 4K など大きな画像の中の小さなフンは、全体を 640px に縮めると小さくなりすぎて見つからないので、
   * タイルに分けて、元の解像度に近い大きさでモデルに渡す (サーバーの TiledDetector と同じ)。
   * 推論はタイルの数 (full なら + 1) だけ行う。結果の grid は、画面にタイルの境目を描くのに使う。
   */
  async _detect(source, sw, sh, { cols = 1, rows = 1, overlap = 0.2, full = false } = {}) {
    const started = performance.now();
    const windows = detectWindows(sw, sh, { cols, rows, overlap, full });
    // 動画やカメラは、タイルの推論を待つ間も先へ進む。全タイルを同じコマから切り出すため、先に元の大きさで
    // 1 枚に写しておく (Python の TiledDetector も、同じフレームの配列を分けている)
    let frame = source;
    if (windows.length > 1) {
      this.frameCanvas ??= document.createElement("canvas");
      const fc = this.frameCanvas;
      if (fc.width !== sw || fc.height !== sh) {
        fc.width = sw;
        fc.height = sh;
      }
      fc.getContext("2d").drawImage(source, 0, 0, sw, sh);
      frame = fc;
    }
    const perTile = [];
    for (const [x1, y1, x2, y2] of windows) {
      perTile.push(await this._detectRegion(frame, x1, y1, x2 - x1, y2 - y1));
    }
    return {
      detections: windows.length === 1 ? perTile[0] : mergeTiles(windows, perTile, this.iou),
      width: sw,
      height: sh,
      tiles: windows.length,
      grid: { cols, rows, full: windows.length > cols * rows, windows: windows.slice(0, cols * rows) },
      inference_ms: Math.round(performance.now() - started),
      notified: [],
    };
  }

  /** source の (sx, sy) から w x h の範囲を 1 回推論する。box はその範囲の中の座標。 */
  async _detectRegion(source, sx, sy, w, h) {
    const lb = letterboxInfo(w, h);
    const { ctx } = this;
    ctx.fillStyle = "rgb(114,114,114)";
    ctx.fillRect(0, 0, INPUT_SIZE, INPUT_SIZE);
    ctx.drawImage(source, sx, sy, w, h, lb.left, lb.top, lb.newW, lb.newH);
    rgbaToTensor(ctx.getImageData(0, 0, INPUT_SIZE, INPUT_SIZE).data, INPUT_SIZE, this.input);

    const tensor = new this.ort.Tensor("float32", this.input, [1, 3, INPUT_SIZE, INPUT_SIZE]);
    const out = (await this.session.run({ [this.session.inputNames[0]]: tensor }))[this.session.outputNames[0]];
    const [, channels, anchors] = out.dims;
    const data = out.data ?? (await out.getData());
    return postprocess(data, channels - 4, anchors, lb, w, h, {
      names: this.names, conf: this.conf, iou: this.iou, targets: this.targets,
    });
  }
}
