// 送る画像の大きさと、検出の枠を画面に重ねる位置の計算。
// 読み込んだだけでは、画面の部品に触らない (Node のテストで読み込めるように)。

// 「自動」のときの長辺。選んだ画像・動画は、縮めると小さなフンの細部が消えて見落とすことがあるので、
// 元の大きさで送る (4K まで)。カメラは送り続けるので軽くする (以前の既定と同じ 960)
export const AUTO_MAX_SIDE = { file: 3840, camera: 960 };
// 送る画像の大きさの上限。サーバーが受け取る上限 (MAX_UPLOAD_BYTES、既定 5MB) より少し小さくし、
// 超えたら縮めて作り直す
export const UPLOAD_LIMIT_BYTES = 4 * 1024 * 1024;
export const MIN_SIDE = 640;

/**
 * 送る画像の長辺。「送信画像の長辺」(maxSide。数か "auto") まで縮める (大きくはしない)。
 * 「自動」なら、選んだ画像・動画 (fromFile) は元の大きさ、カメラは軽い大きさにする。
 */
export function captureLongSide(maxSide, fromFile, longSide) {
  const limit = maxSide === "auto" ? AUTO_MAX_SIDE[fromFile ? "file" : "camera"] : maxSide;
  return Math.min(limit, longSide);
}

/** 長辺を side にしたときの、幅と高さ (元の縦横の比を保つ)。 */
export function scaledSize(width, height, side) {
  const ratio = side / Math.max(width, height);
  return [Math.round(width * ratio), Math.round(height * ratio)];
}

/**
 * 作った JPEG (bytes) がサーバーの上限を超えたときに、作り直す長辺 (0.75 倍、MIN_SIDE まで)。
 * 上限に収まっている・もう縮められないときは null。
 */
export function nextCaptureSide(side, bytes) {
  if (bytes <= UPLOAD_LIMIT_BYTES || side <= MIN_SIDE) return null;
  return Math.max(MIN_SIDE, Math.round(side * 0.75));
}

/**
 * 枠を画面に重ねるための変換。video / img は object-fit: contain なので、表示されている映像の
 * 余白 (offX, offY) と、送った画像の座標から画面の座標への倍率 (k) を求める。
 * stage は表示の大きさ、media は映像そのものの大きさ、resultWidth は検出に送った画像の幅。
 */
export function overlayTransform(stageW, stageH, mediaW, mediaH, resultWidth) {
  const scale = Math.min(stageW / mediaW, stageH / mediaH);
  return {
    offX: (stageW - mediaW * scale) / 2,
    offY: (stageH - mediaH * scale) / 2,
    k: (mediaW / resultWidth) * scale,
  };
}

/** 検出の枠 [x1, y1, x2, y2] (送った画像の座標) を、画面の座標の { x, y, w, h } にする。 */
export function boxToScreen([x1, y1, x2, y2], { offX, offY, k }) {
  return { x: offX + x1 * k, y: offY + y1 * k, w: (x2 - x1) * k, h: (y2 - y1) * k };
}

/**
 * 枠のラベルの位置と幅。画面の端で切れないように横は画面の中に収め、枠の上に置けないときは
 * 枠の中に置く。textWidth は文字の幅 (measureText の結果)。
 */
export function labelPosition(x, y, textWidth, stageW) {
  const w = textWidth + 10;
  return { x: Math.max(0, Math.min(x, stageW - w)), y: y > 22 ? y - 22 : y, w };
}

/**
 * タイル (行ごとに左から並ぶ。detectWindows のタイルの分) の、隣り合うタイルが重なる帯。
 * 画面にタイルの境目を描くのに使う。列の境目は vertical。box は画像の座標の [x1, y1, x2, y2]。
 */
export function tileSeams(windows, cols, width, height) {
  const rows = windows.length / cols;
  const out = [];
  for (let c = 1; c < cols; c++) {
    out.push({ vertical: true, box: [windows[c][0], 0, windows[c - 1][2], height] });
  }
  for (let r = 1; r < rows; r++) {
    out.push({ vertical: false, box: [0, windows[r * cols][1], width, windows[(r - 1) * cols][3]] });
  }
  return out;
}
