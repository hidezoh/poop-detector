// 画面に出す文字列を作る (どこで見張っているか・使っている AI・検出の結果・「詳しく」・通知・鳴らし続ける音・
// 動画のまとめ・表示名)。
// 読み込んだだけでは、画面の部品に触らない (Node のテストで読み込めるように)。

// 画面に出すときの名前。クラス名 (通知の判定に使う) はそのままにして、表示だけ変える。
// ここにないクラスは、クラス名のまま出す。サーバーの通知文 (pipeline.DISPLAY_LABELS) と同じ
export const DISPLAY_LABELS = { Poop: "💩" };
export const displayLabel = (label) => DISPLAY_LABELS[label] ?? label;

// 文の中では、絵文字に言葉を添える (画面の読み上げや、絵文字が出ない古い端末でも分かるように)。
// 枠のラベル (boxLabel) は狭いので、絵文字だけにする
const LABEL_WORDS = { Poop: "フン" };
export const labelText = (label) =>
  (LABEL_WORDS[label] ? `${displayLabel(label)} ${LABEL_WORDS[label]}` : displayLabel(label));

/** 言葉に助詞を付ける (英数字で終わるクラス名 (dog など) は、間をあける)。 */
const withParticle = (word, particle) => (/[\x21-\x7e]$/.test(word) ? `${word} ${particle}` : `${word}${particle}`);

/** 秒を「分:秒」にする (負の値や、数でないものは 0:00)。 */
export function formatTime(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/** 選んだファイルが動画か (MIME の型、なければ拡張子で見る)。 */
export const isVideoFile = (file) =>
  file.type.startsWith("video/") || /\.(mp4|mov|m4v|webm)$/i.test(file.name);

/** ブラウザ内検出の実行環境の表示名。 */
export const backendName = (backend) => (backend === "webgpu" ? "WebGPU" : "WebAssembly");

/** 枠に付けるラベル (表示名と確信度)。 */
export const boxLabel = (d) => `${displayLabel(d.label)} ${(d.confidence * 100).toFixed(0)}%`;

/** タイルの分け方 (ブラウザ内検出の結果の grid)。分けていなければ空。例: 「4x2 + 全体」 */
const gridText = (g) => (g && g.cols * g.rows > 1 ? `${g.cols}x${g.rows}${g.full ? " + 全体" : ""}` : "");

/** 映像の上に描く、タイルの分け方。分けていなければ空。例: 「タイル 4x2 + 全体」 */
export const tileText = (g) => (gridText(g) && `タイル ${gridText(g)}`);


/** 通知の条件を満たしたときの文。選んだ動画では、そのコマの再生位置 (r.videoTime) で書く。 */
export function alertText(r, { fileVideo, now = new Date() }) {
  const labels = r.notified.map(labelText).join(", ");
  return fileVideo
    ? `🔔 動画の ${formatTime(r.videoTime)} で、通知の条件を満たしました (確認用なので送っていません): ${labels}`
    : `🔔 ${now.toLocaleTimeString()} に${r.local ? "検出" : "通知"}: ${labels}`;
}

/** 見つけて鳴らし始めたときの文 (サーバーが通知していないとき)。選んだ動画では、そのコマの再生位置で書く。 */
export function foundText(labels, { fileVideo, videoTime, now = new Date() }) {
  const what = labels.map(labelText).join(", ");
  return fileVideo
    ? `🔔 動画の ${formatTime(videoTime)} で見つけました: ${what}`
    : `🔔 ${now.toLocaleTimeString()} に見つけました: ${what}`;
}

/** 鳴っている間に出す、止めるボタンの文字 (「鳴らさない」ではバイブと画面の表示だけなので「知らせ」)。 */
export const stopAlarmText = (sound) => (sound === "off" ? "🔕 知らせを止める" : "🔕 音を止める");

/** 止めるボタンを押したあとの文。選んだ動画では、押したときの再生位置で書く。 */
export function silencedText({ fileVideo, videoTime, now = new Date() }) {
  const when = fileVideo ? `動画の ${formatTime(videoTime)} で` : `${now.toLocaleTimeString()} に`;
  return `🔕 ${when}止めました。同じフンが見えている間は、もう鳴らしません`;
}

/** 選んだ動画を検出している間の状態 (再生位置 / 長さ、送ったコマ・検出あり)。 */
export function fileVideoStateText(currentTime, duration, stats) {
  return `動画を検出中 ${formatTime(currentTime)} / ${formatTime(duration)} ` +
    `(送ったコマ ${stats.frames}・検出あり ${stats.detected})`;
}

/** 選んだ動画の終わりのまとめ。 */
export function finishText(stats) {
  const first = stats.firstNotifiedAt === null ? "" : ` (最初は ${formatTime(stats.firstNotifiedAt)})`;
  return `動画の終わり: 送ったコマ ${stats.frames}、検出あり ${stats.detected}、` +
    `通知の条件を満たした ${stats.notified} 回${first}`;
}

/** 見つけたものの数 (例: 「💩 フンを 2 つ」)。種類が違えば「、」でつなぐ。見つけていなければ空。 */
function countText(detections) {
  const counts = new Map();
  for (const d of detections) counts.set(d.label, (counts.get(d.label) ?? 0) + 1);
  return [...counts].map(([label, n]) => `${withParticle(labelText(label), "を")} ${n} つ`).join("、");
}

/** 選んだ画像を 1 枚検出したあとの状態。 */
export function imageResultText(detections) {
  const what = countText(detections);
  return what ? `画像から ${what}見つけました (通知・音は出しません)` : "画像からは見つかりませんでした";
}

/** 開いたときに出す、見つけるもの (サーバーの health か、ブラウザ内のモデルの情報から)。 */
export const targetsText = (info) =>
  `見つけるもの: ${(info.target_classes || info.names).map(labelText).join(", ") || "すべて"}`;

/**
 * 監視中・選んだ動画の結果の行。見つけていないときも、確かめた時刻 (選んだ動画は再生位置) を出して、
 * 動き続けていることが分かるようにする。detections は、知らせる対象のクラスだけ (サーバーもブラウザ内も絞ってある)。
 */
export function resultText(detections, { fileVideo = false, videoTime = 0, now = new Date() } = {}) {
  const when = fileVideo ? `動画の ${formatTime(videoTime)}` : now.toLocaleTimeString();
  const what = countText(detections);
  return what ? `${what}見つけています (${when})` : `見つかっていません (${when} に確認)`;
}

// ---------- どこで見張っているか (状態の欄) ----------
// 見張る場所 (place):
//   "server"   サーバーで検出 (LINE などにも知らせられる)
//   "phone"    このスマホの中で検出 (設定で選んだとき・サーバーのない公開版)
//   "fallback" サーバーにつながらず、このスマホの中に切り替えた
//   "relay"    サーバーにつないだカメラ (Tapo など) の映像を受け取り、このスマホの中で検出 (設定の「映像」。#44)
// 古いスマホの狭い画面 (幅 360px) でも 2 行に収まる長さにする。絵文字は飾りで、文だけで分かるように書く。
// 「サーバーにつないだカメラ」は、2 行に収めるため、状態の文では「サーバーのカメラ」と縮める

/** 監視中の状態。サーバーで検出しているとき、LINE などに知らせるかはサーバーの設定で決まる。 */
export function watchingText(place) {
  if (place === "server") return "🖥 サーバーで見張っています。サーバーの設定に応じて、LINE などにも知らせます";
  if (place === "fallback") return "📱 サーバーにつながらず、このスマホの中で見張っています。LINE には送りません";
  if (place === "relay") return "📷 サーバーのカメラの映像を、このスマホの中で見張っています。LINE には送りません";
  return "📱 このスマホの中で見張っています。音とバイブで知らせます (LINE には送りません)";
}

/** 止まっているときの状態。開始したら、どこで見張るかを出す。 */
export function idleText(place) {
  if (place === "server") return "停止中。開始すると、サーバーで見張ります";
  if (place === "fallback") return "停止中。サーバーにつながりません。開始すると、このスマホの中で見張ります";
  if (place === "relay") return "停止中。開始すると、サーバーのカメラの映像を、このスマホの中で見張ります";
  return "停止中。開始すると、このスマホの中で見張ります (LINE には送りません)";
}

/** 映像の欄に、監視を始める前に出す案内。 */
export const placeholderText = (source) => (source === "server"
  ? "「監視を開始」を押すと、サーバーにつないだカメラの映像が出ます"
  : "「監視を開始」を押すとカメラが起動します");

export const CONNECTING_TEXT = "🖥 サーバーにつないでいます…";

/** WebSocket が切れて、つなぎ直すのを待っている間 (この間は検出していない)。 */
export const reconnectingText = (sec) => `🖥 サーバーにつなぎ直しています (${sec} 秒後)。この間は見張っていません`;

// モデル (約 12MB) と ONNX Runtime Web (WebAssembly 約 11MB、WebGPU 約 22MB) を読み込む
export const PREPARING_TEXT = "📱 このスマホで使う AI を準備しています (初回は 25〜35MB ほどダウンロードします)";

export const SERVER_LOST_TEXT = "サーバーにつながりません";
export const TOKEN_NEEDED_TEXT = "設定の「アクセストークン」を入れてください";
export const TOKEN_WRONG_TEXT = "トークンが違います (設定を確認)";

// モデルがないとき。一般向けの文を状態の欄に、開発者向けの文 (置き方) を「詳しく」に出す
export const MODEL_MISSING_TEXT = "見張るための AI が見つかりません。設置した人に連絡してください";
export const MODEL_MISSING_NOTE =
  "web-camera/vendor/ に ONNX Runtime Web かモデルがありません (python scripts/prepare_web.py で置く)";
// サーバーが、一覧ファイルにない手元のモデルを使っているとき。このスマホに配るのに、トークンが要る (#40)
export const MODEL_TOKEN_NOTE =
  "サーバーのモデルは一覧ファイルにない手元のモデルなので、このスマホで使うにはアクセストークンが要ります";

// ---------- 使っている AI (#43 の 2。#40 で、新しい版に切り替わったら表示も変わる) ----------

const NBSP = "\u00a0";

/**
 * 状態の欄に出す「使っている AI」。info は、このスマホの中で検出するときは vendor/model.json、
 * サーバーで検出するときは /api/health の model。一覧ファイルの版は、表示名 (用途で表した名前) と版を出す。
 * 一覧ファイルにない手元のモデルは「手元で用意した AI」と出す (ファイル名・パスは出さない)。
 * 分からない (以前の model.json・以前のサーバー) ときは空 (行を出さない)。
 */
export function modelLineText(info) {
  if (!info) return "";
  if (info.source === "local") return "手元で用意した AI を使っています";
  const name = info.label || info.name;
  if (!name) return "";
  // 狭い画面で 2 行になっても「(第 1 版)」の途中で切れないように、版の中は改行しない空白にする
  return Number.isInteger(info.version) ? `使っている AI: ${name} (第${NBSP}${info.version}${NBSP}版)` : `使っている AI: ${name}`;
}

/** 設定の「見張る場所」で「サーバー」を選んでいても、このスマホの中で見張るときの説明。 */
export function placeHintText(place) {
  if (place === "fallback") return "今はサーバーにつながらないため、このスマホの中で見張ります (LINE には送りません)";
  if (place === "phone") return "このページにはサーバーがないため、このスマホの中で見張ります (LINE には送りません)";
  return "";
}

// ---------- サーバーにつないだカメラ (設定の「映像」。#44) ----------

/** 監視を始めるときに、サーバーにつないだカメラがあるかを確かめている間。 */
export const RELAY_CHECKING_TEXT = "📷 サーバーのカメラを確かめています…";
export const NO_SERVER_CAMERA_TEXT = "サーバーにカメラがつながっていません。設定の「映像」を確かめてください";

/** サーバーにつないだカメラを使えないとき (relay.js の fetchCameras の status ごと) の状態。 */
export function relayUnavailableText(status) {
  if (status === "token") return TOKEN_NEEDED_TEXT;
  if (status === "badToken") return TOKEN_WRONG_TEXT;
  if (status === "none") return NO_SERVER_CAMERA_TEXT;
  if (status === "noserver") return "このページにはサーバーがないため、サーバーのカメラは使えません";
  return SERVER_LOST_TEXT;
}

/** コマを受け取れなかったとき (relay.js の FrameError の kind ごと) の状態。次の間隔で取り直す。 */
export function frameErrorText(kind) {
  if (kind === "starting") return "📷 サーバーのカメラの映像を待っています…";
  if (kind === "stale") return "📷 サーバーのカメラの映像が届きません。カメラの電源や接続を確かめてください";
  if (kind === "none") return NO_SERVER_CAMERA_TEXT;
  if (kind === "token") return TOKEN_WRONG_TEXT;
  if (kind === "decode") return "📷 サーバーのカメラの映像を読み込めません";
  return SERVER_LOST_TEXT;
}

/**
 * 設定の「映像」に添える説明。status は fetchCameras の status (確かめている間は null)、selected は選んでいる値。
 * サーバーにつないだカメラを選べない理由は、それを選んでいるときと、トークンが要るときだけ出す
 * (Tapo などを使わない人に、毎回「選べません」と出さないため)。
 */
export function sourceHintText(status, selected) {
  // カメラがあるかは、トークンがないと分からない
  if (status === "token") return "サーバーにつないだカメラを使うには、アクセストークンが要ります";
  if (status === "badToken") return "アクセストークンが違うため、サーバーにつないだカメラがあるか確かめられません";
  if (selected !== "server") return "";
  if (status === "ok") return "サーバーにつないだカメラの映像は、このスマホの中で見張ります (LINE には送りません)";
  if (status === null || status === undefined) return "サーバーにつないだカメラがあるか、確かめています…";
  if (status === "none") return "サーバーにカメラがつながっていないため、選べません";
  if (status === "noserver") return "このページにはサーバーがないため、選べません";
  return "サーバーにつながらないため、選べません";
}

// ---------- 「詳しく」 (技術的な情報) ----------

const PLACE_NAMES = {
  server: "サーバー",
  phone: "このスマホ (ブラウザの中)",
  fallback: "このスマホ (サーバーにつながらないため)",
  relay: "このスマホ (ブラウザの中)",
};

/** 「詳しく」の映像の行。 */
function videoText(place) {
  if (place === "server") return "サーバーに送ります";
  if (place === "relay") return "サーバーにつないだカメラから受け取ります";
  return "このスマホの外に送りません";
}

/** サーバーにつないだカメラから受け取った最後のコマ (番号・届いてからの秒数・検出し直さなかったか)。 */
export function frameText(f) {
  if (!f) return null;
  const parts = [f.seq === null || f.seq === undefined ? "番号なし" : `番号 ${f.seq}`];
  if (Number.isFinite(f.age)) parts.push(`届いてから ${f.age.toFixed(1)} 秒`);
  if (f.same) parts.push("前と同じなので検出していません");
  return parts.join("・");
}

/**
 * ブラウザ内検出のモデル (vendor/model.json)。名前・版・SHA-256 の先頭のうち、あるものだけ出す。
 * 手元で用意したモデルは名前を持たない。どれもない (古い model.json) ときは null。
 */
export function modelText(info) {
  const sha = info?.sha256 ? `SHA-256 ${info.sha256.slice(0, 12)}` : "";
  let name = "";
  if (info?.name) name = info.version == null ? info.name : `${info.name} v${info.version}`;
  else if (info?.source === "local") name = "手元で用意したモデル";
  if (name && sha) return `${name} (${sha})`;
  return name || sha || null;
}

/**
 * 「詳しく」の「モデルの確認」(新しい版を最後に確かめた結果。#40)。kind:
 *   latest      確かめた。新しい版はない
 *   preparing   新しい版 (info) を見つけ、裏で準備している (今の版で検出を続ける)
 *   ready       新しい版を準備した。次の検出から使う
 *   switched    新しい版に切り替えた
 *   failed      新しい版を読み込めなかった。今の版で続ける (error)
 *   unreachable model.json を取り直せなかった。今の版で続ける (error)
 *   server      サーバーのモデルを確かめた (サーバーで検出しているとき)
 */
export function modelCheckText(kind, { now = new Date(), info = null, error = "" } = {}) {
  const t = now.toLocaleTimeString();
  const which = modelText(info) ?? "名前なし";
  if (kind === "preparing") return `${t} に新しい版 (${which}) を見つけ、準備しています`;
  if (kind === "ready") return `${t} に新しい版 (${which}) を準備しました。次の検出から使います`;
  if (kind === "switched") return `${t} に新しい版 (${which}) に切り替えました`;
  if (kind === "failed") return `${t} に新しい版を読み込めませんでした。今の版で続けます (${error})`;
  if (kind === "unreachable") return `${t} に確かめられませんでした。今の版で続けます (${error})`;
  if (kind === "server") return `${t} にサーバーのモデルを確認`;
  return `${t} に確認 (新しい版はありません)`;
}

/**
 * 「詳しく」に出す行 ([見出し, 値] の配列)。分からない項目は出さない。
 * d.place: 見張る場所、d.transport: サーバーとの通信 ("ws" / "http")、d.server: サーバーを確かめた結果、
 * d.frame: サーバーにつないだカメラの最後のコマ (frameText)、d.model: このスマホの中で使うモデル (vendor/model.json)、
 * d.serverModel: サーバーのモデル (/api/health の model)、d.modelCheck: 新しい版を最後に確かめた結果、
 * d.loading: AI の準備の途中の段階、d.result: 最後の結果 (elapsedMs は往復の時間)、
 * d.error: 最後のエラー、d.note: 開発者向けの案内
 */
export function detailRows(d) {
  const rows = [];
  const add = (key, value) => { if (value !== null && value !== undefined && value !== "") rows.push([key, String(value)]); };
  add("検出する場所", PLACE_NAMES[d.place]);
  add("映像", videoText(d.place));
  add("サーバー", d.server);
  if (d.place === "relay") add("コマ", frameText(d.frame));
  if (d.place === "server") {
    add("通信", d.transport === "http" ? "HTTP (POST)" : "WebSocket");
    add("モデル", d.serverModel && modelText(d.serverModel)); // /api/health には SHA-256 がない
  } else {
    add("モデル", d.model && modelText(d.model));
  }
  add("モデルの確認", d.modelCheck);
  add("準備", d.loading);
  const r = d.result;
  if (r) {
    if (r.local) {
      add("実行環境", r.backend);
      add("タイル", gridText(r.grid) || "分割なし");
    }
    add("推論", `${r.inference_ms} ms`);
    if (!r.local && r.elapsedMs != null) add("往復", `${Math.round(r.elapsedMs)} ms`);
    add("検出", `${r.detections.length} 件`);
    if (r.width) add("画像", `${r.width}x${r.height}`);
  }
  add("最後のエラー", d.error);
  add("開発者向け", d.note);
  return rows;
}
