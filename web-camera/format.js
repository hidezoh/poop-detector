// 画面に出す文字列を作る (検出の結果・通知・鳴らし続ける音・動画のまとめ・表示名)。
// 読み込んだだけでは、画面の部品に触らない (Node のテストで読み込めるように)。

// 画面に出すときの名前。クラス名 (通知の判定に使う) はそのままにして、表示だけ変える。
// ここにないクラスは、クラス名のまま出す。サーバーの通知文 (pipeline.DISPLAY_LABELS) と同じ
export const DISPLAY_LABELS = { Poop: "💩" };
export const displayLabel = (label) => DISPLAY_LABELS[label] ?? label;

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

/** タイルの分け方 (ブラウザ内検出の結果の grid)。分けていなければ空。例: 「タイル 4x2 + 全体」 */
export const tileText = (g) =>
  (g && g.cols * g.rows > 1 ? `タイル ${g.cols}x${g.rows}${g.full ? " + 全体" : ""}` : "");

/** 検出の結果の 1 行 (件数・推論の時間と、往復の時間か、ブラウザ内の実行環境とタイルの分け方)。 */
export function metricsText(r, elapsedMs) {
  return r.local
    ? `検出 ${r.detections.length} 件 / 推論 ${r.inference_ms} ms (${r.backend}、${tileText(r.grid) || "分割なし"})`
    : `検出 ${r.detections.length} 件 / 推論 ${r.inference_ms} ms / 往復 ${Math.round(elapsedMs)} ms`;
}

/** 通知の条件を満たしたときの文。選んだ動画では、そのコマの再生位置 (r.videoTime) で書く。 */
export function alertText(r, { fileVideo, now = new Date() }) {
  const labels = r.notified.map(displayLabel).join(", ");
  return fileVideo
    ? `🔔 動画の ${formatTime(r.videoTime)} で、通知の条件を満たしました (確認用なので送っていません): ${labels}`
    : `🔔 ${now.toLocaleTimeString()} に${r.local ? "検出" : "通知"}: ${labels}`;
}

/** 見つけて鳴らし始めたときの文 (サーバーが通知していないとき)。選んだ動画では、そのコマの再生位置で書く。 */
export function foundText(labels, { fileVideo, videoTime, now = new Date() }) {
  const what = labels.map(displayLabel).join(", ");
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

/** 選んだ画像を 1 枚検出したあとの状態。 */
export const imageResultText = (n) =>
  (n ? `画像から ${n} 件検出しました (通知・音は出しません)` : "画像からは検出されませんでした");

/** 開いたときに出す、検出の対象 (サーバーの health か、ブラウザ内のモデルの情報から)。 */
export const targetsText = (info) =>
  `検出対象: ${(info.target_classes || info.names).join(", ") || "すべて"}`;
