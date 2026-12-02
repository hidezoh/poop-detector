// サーバーにつないだカメラ (RTSP。Tapo など) の映像を受け取る (#44)。
// ブラウザは RTSP を受け取れないので、poopcam-server がカメラを読み、最新のコマを JPEG で配る (GET api/frame)。
// PWA は検出の間隔ごとに 1 コマ取り、ブラウザの中で検出する。
// 読み込んだだけでは、画面の部品に触らない (Node のテストで読み込めるように)。fetch と画像の読み込みは差し替えられる。

export const CAMERAS_PATH = "api/cameras";
export const FRAME_PATH = "api/frame";

/** トークンは URL に入れず、Authorization ヘッダーで送る (アクセスログに残さないため)。 */
export const authHeaders = (token) => (token ? { Authorization: `Bearer ${token}` } : {});

const defaultFetch = (...args) => globalThis.fetch(...args);

/** ヘッダーのコマの番号 (X-Frame-Seq) を数にする。ない・0 以上の整数でないときは null。 */
export function parseSeq(value) {
  if (value === null || value === undefined || !/^\s*\d+\s*$/.test(value)) return null;
  const n = Number(value);
  return Number.isSafeInteger(n) ? n : null;
}

/** 前と同じ番号のコマか。番号が分からないときは、同じとはみなさない (検出する)。 */
export const isSameFrame = (seq, lastSeq) => seq !== null && seq === lastSeq;

/**
 * カメラの一覧の frame_path を、このページと同じ場所の api/ の下だけに限る。
 * トークンを付けて取りに行くので、ほかのサイトや上の階層に送らないため。使えなければ api/frame。
 */
export function framePath(camera) {
  const p = camera?.frame_path;
  return typeof p === "string" && /^api\/[A-Za-z0-9_\-/]+$/.test(p) && !p.includes("//") ? p : FRAME_PATH;
}

/**
 * サーバーにつないだカメラがあるかを確かめる (GET api/cameras。トークンが要る)。
 * status: ok (カメラあり)・none (サーバーはあるがカメラがない)・token (トークンが要る)・badToken (トークンが違う)・
 *         noserver (サーバーのないページ。404 か HTML)・down (つながらない・5xx)。
 * detail は「詳しく」に出す技術的な説明。
 */
export async function fetchCameras(token, { fetchImpl = defaultFetch } = {}) {
  let res;
  try {
    res = await fetchImpl(CAMERAS_PATH, { headers: authHeaders(token), cache: "no-store" });
  } catch (e) {
    return { status: "down", cameras: [], detail: `つながりません (${CAMERAS_PATH}: ${e.message})` };
  }
  if (res.status === 401) {
    return token
      ? { status: "badToken", cameras: [], detail: "トークンが違います (api/cameras が 401)" }
      : { status: "token", cameras: [], detail: "トークンが要ります (api/cameras が 401)" };
  }
  if (res.status === 404) return { status: "noserver", cameras: [], detail: "なし (api/cameras が 404)" };
  if (!res.ok) return { status: "down", cameras: [], detail: `つながりません (api/cameras が ${res.status})` };
  let cameras;
  try {
    cameras = (await res.json()).cameras; // 静的ホスティングが HTML を返したときはここで失敗する
  } catch {
    return { status: "noserver", cameras: [], detail: "なし (api/cameras が HTML。静的ホスティング)" };
  }
  if (!Array.isArray(cameras) || cameras.length === 0) {
    return { status: "none", cameras: [], detail: "つながっています (サーバーにつないだカメラはありません)" };
  }
  return { status: "ok", cameras, detail: `つながっています (サーバーにつないだカメラ ${cameras.length} 台)` };
}

/** api/frame で、コマを受け取れなかった。kind は画面に出す文の種類 (format.js の frameErrorText)。 */
export class FrameError extends Error {
  constructor(kind, detail) {
    super(detail);
    this.name = "FrameError";
    this.kind = kind;
    this.detail = detail;
  }
}

/**
 * api/frame の失敗を、画面に出す種類に分ける。
 * starting: カメラにつないでいるところ (まだコマがない)・stale: コマが届かない (カメラにつながらない)・
 * token: トークンが違う・none: サーバーにカメラがない・lost: サーバーにつながらない (そのほかの失敗)
 */
export function frameErrorKind(status, reason) {
  if (status === 401) return "token";
  if (status === 404) return "none";
  if (status === 503 && (reason === "starting" || reason === "stale")) return reason;
  return "lost";
}

// カメラにつなぐのは、ふつう数秒で済む。サーバーは、最初のコマが届くまで starting を返し続ける (カメラの電源が
// 切れている・URL が違うときも) ので、これより長く続いたら、映像が届かない (stale) として知らせる
export const STARTING_LIMIT_SEC = 20;

/** 受け取れなかった種類を、待った秒数で見直す。starting が STARTING_LIMIT_SEC 続いたら stale にする。 */
export const waitedKind = (kind, waitedSec) => (kind === "starting" && waitedSec >= STARTING_LIMIT_SEC ? "stale" : kind);

/**
 * JPEG を、検出と表示に使える画像にする。createImageBitmap がない古いブラウザ (iOS 14 の Safari など) は img で読む。
 * 戻り値の close() で、読み込んだ画像のメモリを手放す (4K で約 33MB)。
 */
export async function decodeImage(blob) {
  if (globalThis.createImageBitmap) {
    const bitmap = await globalThis.createImageBitmap(blob);
    return { image: bitmap, width: bitmap.width, height: bitmap.height, close: () => bitmap.close() };
  }
  const url = URL.createObjectURL(blob);
  try {
    const img = new Image();
    img.src = url;
    await img.decode();
    return { image: img, width: img.naturalWidth, height: img.naturalHeight, close() {} };
  } finally {
    URL.revokeObjectURL(url);
  }
}

/**
 * サーバーにつないだカメラの最新のコマを取る (GET path。トークンは Authorization ヘッダー)。
 * 前と同じ番号 (lastSeq) のコマなら、本文を読まずにやめて { same: true } を返す (同じ 1 コマを何度も検出して
 * 「続けて見つけた」と数えないため。通信量も減らす)。新しいコマなら { same: false, frame } (frame は decodeImage の形)。
 * 受け取れなければ FrameError を投げる。
 */
export async function fetchFrame(path, { token, lastSeq = null, fetchImpl = defaultFetch, decode = decodeImage } = {}) {
  let res;
  try {
    res = await fetchImpl(path, { headers: authHeaders(token), cache: "no-store" });
  } catch (e) {
    throw new FrameError("lost", `${path}: ${e.message}`);
  }
  if (!res.ok) {
    let body = {};
    try {
      body = await res.json();
    } catch { /* JSON でない (途中の Cloudflare のエラーの画面など) */ }
    const detail = typeof body?.detail === "string" ? `: ${body.detail}` : "";
    throw new FrameError(frameErrorKind(res.status, body?.reason), `${path} が ${res.status}${detail}`);
  }
  const seq = parseSeq(res.headers.get("X-Frame-Seq"));
  const ageHeader = res.headers.get("X-Frame-Age");
  const age = ageHeader === null || ageHeader.trim() === "" ? NaN : Number(ageHeader);
  const info = { seq, age: Number.isFinite(age) ? age : null };
  if (isSameFrame(seq, lastSeq)) {
    try {
      await res.body?.cancel(); // 残りを受け取らない
    } catch { /* もう読み終えていた */ }
    return { ...info, same: true };
  }
  const type = res.headers.get("Content-Type") ?? "";
  if (!type.startsWith("image/")) throw new FrameError("decode", `${path} の応答が画像ではありません (${type || "型なし"})`);
  let frame;
  try {
    frame = await decode(await res.blob());
  } catch (e) {
    throw new FrameError("decode", `${path} の画像を読み込めません: ${e.message}`);
  }
  return { ...info, same: false, frame };
}
