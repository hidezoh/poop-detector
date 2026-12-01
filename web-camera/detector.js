// ブラウザの中だけでフンを検出する (サーバー不要)。
// ONNX Runtime Web で poop.onnx を動かす。WebGPU が使えれば GPU、なければ WebAssembly (CPU)。
// 前処理 (letterbox) と後処理 (しきい値・NMS) は src/poopcam/detector.py と同じ手順。
//
// 準備: python scripts/prepare_web.py で web-camera/vendor/ に ONNX Runtime Web とモデルを置く。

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
   * @param {string} o.modelUrl  poop.onnx の場所
   * @param {string} o.namesUrl  クラス名などの JSON ({ names: [...], target_classes: [...] })
   * @param {"auto"|"wasm"|"webgpu"} o.backend
   * @param {(text: string) => void} o.onStatus 読み込みの進み具合を知らせる
   */
  static async create({ modelUrl, namesUrl, backend = "auto", onStatus = () => {} }) {
    onStatus("モデルの設定を読み込み中…");
    const info = await (await fetch(namesUrl)).json();

    const kind = await pickBackend(backend);
    onStatus(`ONNX Runtime (${kind === "webgpu" ? "WebGPU" : "WebAssembly"}) を読み込み中…`);
    const ort = await import(kind === "webgpu" ? "./vendor/ort/ort.webgpu.min.mjs" : "./vendor/ort/ort.wasm.min.mjs");
    ort.env.wasm.wasmPaths = ORT_DIR;
    // スレッドを使うには crossOriginIsolated が必要。使えない環境では 1 スレッドで動かす
    ort.env.wasm.numThreads = self.crossOriginIsolated ? Math.min(4, navigator.hardwareConcurrency || 1) : 1;

    onStatus("モデルをダウンロード中…");
    const res = await fetch(modelUrl);
    if (!res.ok) throw new Error(`モデルを取得できません (${res.status}): ${modelUrl}`);
    const bytes = new Uint8Array(await res.arrayBuffer());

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
  }

  /**
   * source (video / img / canvas) の 1 枚を検出する。box は source の座標。
   * 入力のバッファ (this.input) とセッションを共有しているので、推論は受け付けた順に 1 つずつ行う
   * (監視の停止・再開や画像の検出が、実行中の推論と重なっても混ざらないように)。
   */
  detect(source, sw, sh) {
    const run = this.idle.then(() => this._detect(source, sw, sh));
    this.idle = run.then(() => {}, () => {}); // 失敗しても次の推論は行う
    return run;
  }

  /**
   * セッションが持つ WebAssembly / GPU のメモリを解放する。実行中の推論は終わるまで待つ。
   * 解放したあとの detect() は失敗するので、新しい BrowserDetector を作り直すこと。
   */
  async release() {
    await this.idle;
    await this.session.release();
  }

  async _detect(source, sw, sh) {
    const started = performance.now();
    const lb = letterboxInfo(sw, sh);
    const { ctx } = this;
    ctx.fillStyle = "rgb(114,114,114)";
    ctx.fillRect(0, 0, INPUT_SIZE, INPUT_SIZE);
    ctx.drawImage(source, 0, 0, sw, sh, lb.left, lb.top, lb.newW, lb.newH);
    rgbaToTensor(ctx.getImageData(0, 0, INPUT_SIZE, INPUT_SIZE).data, INPUT_SIZE, this.input);

    const tensor = new this.ort.Tensor("float32", this.input, [1, 3, INPUT_SIZE, INPUT_SIZE]);
    const out = (await this.session.run({ [this.session.inputNames[0]]: tensor }))[this.session.outputNames[0]];
    const [, channels, anchors] = out.dims;
    const data = out.data ?? (await out.getData());
    const detections = postprocess(data, channels - 4, anchors, lb, sw, sh, {
      names: this.names, conf: this.conf, iou: this.iou, targets: this.targets,
    });
    return {
      detections,
      width: sw,
      height: sh,
      inference_ms: Math.round(performance.now() - started),
      notified: [],
    };
  }
}
