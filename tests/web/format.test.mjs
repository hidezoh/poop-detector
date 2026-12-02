// web-camera/format.js のテスト。画面に出す文字列が、app.js から切り出す前と同じかを確かめる。
// 実行: node --test tests/web/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import {
  CONNECTING_TEXT, MODEL_MISSING_NOTE, MODEL_MISSING_TEXT, NO_SERVER_CAMERA_TEXT, PREPARING_TEXT, RELAY_CHECKING_TEXT,
  SERVER_LOST_TEXT, TOKEN_NEEDED_TEXT, TOKEN_WRONG_TEXT,
  alertText, backendName, boxLabel, detailRows, displayLabel, fileVideoStateText, finishText, formatTime, foundText,
  frameErrorText, frameText, idleText, imageResultText, isVideoFile, labelText, modelCheckText, modelLineText, modelText,
  placeHintText,
  placeholderText, reconnectingText, relayUnavailableText, resultText, silencedText, sourceHintText, stopAlarmText,
  targetsText, tileText, watchingText,
} from "../../web-camera/format.js";

test("formatTime: 分:秒 (秒は 2 桁、負や数でないものは 0:00)", () => {
  assert.deepEqual([0, 1.9, 59, 60, 61.5, 600, -3, NaN, undefined].map(formatTime),
    ["0:00", "0:01", "0:59", "1:00", "1:01", "10:00", "0:00", "0:00", "0:00"]);
});

test("displayLabel・boxLabel: Poop だけ 💩、ほかのクラスはそのまま", () => {
  assert.equal(displayLabel("Poop"), "💩");
  assert.equal(displayLabel("dog"), "dog");
  assert.equal(boxLabel({ label: "Poop", confidence: 0.805 }), "💩 81%");
  assert.equal(boxLabel({ label: "Home", confidence: 0.5 }), "Home 50%");
});

test("labelText: 文の中では、絵文字に言葉を添える (絵文字が出ない端末・読み上げでも分かる)", () => {
  assert.equal(labelText("Poop"), "💩 フン");
  assert.equal(labelText("dog"), "dog");
});

test("isVideoFile: MIME の型か、拡張子で見る", () => {
  const f = (type, name) => ({ type, name });
  assert.equal(isVideoFile(f("video/mp4", "a.mp4")), true);
  assert.equal(isVideoFile(f("", "rec.MOV")), true); // 型が空の端末でも拡張子で分かる
  assert.equal(isVideoFile(f("", "clip.webm")), true);
  assert.equal(isVideoFile(f("image/png", "a.png")), false);
  assert.equal(isVideoFile(f("", "a.jpg")), false);
});

test("backendName: webgpu だけ WebGPU、ほかは WebAssembly", () => {
  assert.deepEqual(["webgpu", "wasm", undefined].map(backendName), ["WebGPU", "WebAssembly", "WebAssembly"]);
});

test("tileText: タイルの分け方 (分けていなければ空)", () => {
  assert.equal(tileText({ cols: 4, rows: 2, full: true }), "タイル 4x2 + 全体");
  assert.equal(tileText({ cols: 3, rows: 2, full: false }), "タイル 3x2");
  assert.equal(tileText({ cols: 1, rows: 1, full: false }), "");
  assert.equal(tileText(undefined), "");
});

test("detailRows: このスマホの中は、実行環境・タイル・推論の時間・モデル (vendor/model.json)", () => {
  const model = {
    source: "release", name: "poop-overhead", version: 1,
    sha256: "1dff294f35c97038045c41cd033d449bac20258c53ffbabbf7d9c5a1b80f18a5",
  };
  const result = {
    local: true, backend: "WebGPU", grid: { cols: 4, rows: 2, full: true }, inference_ms: 88,
    detections: [{ label: "Poop" }], width: 1280, height: 720, elapsedMs: 88,
  };
  assert.deepEqual(detailRows({ place: "phone", transport: "ws", model, result }), [
    ["検出する場所", "このスマホ (ブラウザの中)"],
    ["映像", "このスマホの外に送りません"],
    ["モデル", "poop-overhead v1 (SHA-256 1dff294f35c9)"],
    ["実行環境", "WebGPU"],
    ["タイル", "4x2 + 全体"],
    ["推論", "88 ms"],
    ["検出", "1 件"],
    ["画像", "1280x720"],
  ]);
  // タイルに分けていない・サーバーにつながらず切り替えた (サーバーを確かめた結果と、エラー・開発者向けの案内も出す)
  const rows = detailRows({
    place: "fallback", transport: "ws", server: "つながりません (api/health が 502)",
    result: { ...result, backend: "WebAssembly", grid: { cols: 1, rows: 1, full: false } },
    error: "vendor/model.onnx がありません (404)", note: MODEL_MISSING_NOTE,
  });
  assert.deepEqual(rows.slice(0, 3), [
    ["検出する場所", "このスマホ (サーバーにつながらないため)"],
    ["映像", "このスマホの外に送りません"],
    ["サーバー", "つながりません (api/health が 502)"],
  ]);
  assert.deepEqual(rows.find(([k]) => k === "タイル"), ["タイル", "分割なし"]);
  assert.deepEqual(rows.slice(-2), [["最後のエラー", "vendor/model.onnx がありません (404)"], ["開発者向け", MODEL_MISSING_NOTE]]);
});

test("detailRows: サーバーは、通信 (WebSocket / HTTP)・サーバーのモデル (/api/health)・推論と往復の時間", () => {
  const result = { local: false, inference_ms: 33.4, elapsedMs: 281.6, detections: [], width: 960, height: 540 };
  const model = { source: "release", name: "poop-overhead", version: 1, sha256: "ab" }; // このスマホのモデルは出さない
  const serverModel = { source: "release", name: "poop-overhead", version: 2, label: "高い所に置いたカメラ向け" };
  const modelCheck = "12:00:00 に確認 (新しい版はありません)";
  assert.deepEqual(detailRows({
    place: "server", transport: "ws", server: "つながっています", model, serverModel, modelCheck, result,
  }), [
    ["検出する場所", "サーバー"],
    ["映像", "サーバーに送ります"],
    ["サーバー", "つながっています"],
    ["通信", "WebSocket"],
    ["モデル", "poop-overhead v2"],
    ["モデルの確認", modelCheck],
    ["推論", "33.4 ms"],
    ["往復", "282 ms"],
    ["検出", "0 件"],
    ["画像", "960x540"],
  ]);
  // 結果がまだなく、AI の準備の途中
  assert.deepEqual(detailRows({ place: "server", transport: "http" }), [
    ["検出する場所", "サーバー"], ["映像", "サーバーに送ります"], ["通信", "HTTP (POST)"],
  ]);
  assert.deepEqual(detailRows({ place: "phone", loading: "モデルをダウンロード中…" }).at(-1), ["準備", "モデルをダウンロード中…"]);
});

test("detailRows: サーバーにつないだカメラは、このスマホの中で検出し、受け取ったコマの番号を出す", () => {
  const model = { source: "release", name: "poop-overhead", version: 1, sha256: "1dff294f35c97038" };
  const result = {
    local: true, backend: "WebAssembly", grid: { cols: 4, rows: 2, full: true }, inference_ms: 575,
    detections: [{ label: "Poop" }], width: 3840, height: 2160,
  };
  const server = "つながっています (サーバーにつないだカメラ 1 台)";
  assert.deepEqual(detailRows({ place: "relay", transport: "ws", server, frame: { seq: 12, age: 0.04 }, model, result }), [
    ["検出する場所", "このスマホ (ブラウザの中)"],
    ["映像", "サーバーにつないだカメラから受け取ります"],
    ["サーバー", server],
    ["コマ", "番号 12・届いてから 0.0 秒"],
    ["モデル", "poop-overhead v1 (SHA-256 1dff294f35c9)"],
    ["実行環境", "WebAssembly"],
    ["タイル", "4x2 + 全体"],
    ["推論", "575 ms"],
    ["検出", "1 件"],
    ["画像", "3840x2160"],
  ]);
  // まだコマを受け取っていない
  assert.equal(detailRows({ place: "relay" }).find(([k]) => k === "コマ"), undefined);
});

test("frameText: 番号・届いてからの秒数・前と同じで検出しなかったこと", () => {
  assert.equal(frameText({ seq: 3, age: 1.26 }), "番号 3・届いてから 1.3 秒");
  assert.equal(frameText({ seq: 3, age: 3.1, same: true }), "番号 3・届いてから 3.1 秒・前と同じなので検出していません");
  assert.equal(frameText({ seq: null, age: null }), "番号なし");
  assert.equal(frameText(null), null);
});

test("modelText: vendor/model.json にある分だけ (名前・版・SHA-256 の先頭)", () => {
  const sha = "1dff294f35c97038045c41cd033d449bac20258c53ffbabbf7d9c5a1b80f18a5";
  assert.equal(modelText({ source: "release", name: "poop-overhead", version: 2, sha256: sha }),
    "poop-overhead v2 (SHA-256 1dff294f35c9)");
  // 手元のモデル (prepare_web.py --model) は名前を持たない (パスも出さない)
  assert.equal(modelText({ source: "local", name: null, version: null, sha256: sha }), "手元で用意したモデル (SHA-256 1dff294f35c9)");
  assert.equal(modelText({ names: ["Home", "Poop"], target_classes: ["Poop"] }), null); // 以前の model.json
  assert.equal(modelText(null), null);
});

test("modelLineText: 使っている AI を、表示名と版で出す (#43 の 2)", () => {
  const release = { source: "release", name: "poop-overhead", version: 1, label: "高い所に置いたカメラ向け" };
  assert.equal(modelLineText(release), "使っている AI: 高い所に置いたカメラ向け (第\u00a01\u00a0版)");
  // 新しい版に切り替わったら (#40)、版の表示も変わる
  assert.equal(modelLineText({ ...release, version: 2 }), "使っている AI: 高い所に置いたカメラ向け (第\u00a02\u00a0版)");
  // サーバーの /api/health の model も同じ形 (SHA-256 はない)
  assert.equal(modelLineText({ source: "release", name: "poop-overhead", version: 3, label: "高い所に置いたカメラ向け" }),
    "使っている AI: 高い所に置いたカメラ向け (第\u00a03\u00a0版)");
  // 表示名がなければ名前で。版がなければ版を出さない
  assert.equal(modelLineText({ source: "release", name: "poop-overhead", version: 1 }), "使っている AI: poop-overhead (第\u00a01\u00a0版)");
  assert.equal(modelLineText({ source: "release", label: "高い所に置いたカメラ向け" }), "使っている AI: 高い所に置いたカメラ向け");
  // 一覧ファイルにない手元のモデルは、ファイル名・パスを出さない
  const local = { source: "local", name: null, version: null, label: null, sha256: "ab", url: "models/local-0123.onnx" };
  assert.equal(modelLineText(local), "手元で用意した AI を使っています");
  // 分からない (以前の model.json・以前のサーバー) ときは出さない
  assert.equal(modelLineText({ names: ["Home", "Poop"], target_classes: ["Poop"] }), "");
  assert.equal(modelLineText(null), "");
  // 版の中は、改行しない空白 (狭い画面で「(第 1 版)」の途中で切れない)
  assert.equal(modelLineText(release).replaceAll("\u00a0", " "), "使っている AI: 高い所に置いたカメラ向け (第 1 版)");
  // 専門用語 (ONNX・SHA-256・ファイル名) を出さない
  for (const text of [modelLineText(release), modelLineText(local)]) {
    assert.doesNotMatch(text, /onnx|SHA|vendor|model\.json|poop-overhead/i);
  }
});

test("modelCheckText: 新しい版を確かめた結果 (「詳しく」)", () => {
  const now = new Date(2026, 11, 2, 12, 0, 0);
  const t = now.toLocaleTimeString();
  const info = { source: "release", name: "poop-overhead", version: 2, sha256: "1dff294f35c97038045c41cd033d449b" };
  assert.equal(modelCheckText("latest", { now }), `${t} に確認 (新しい版はありません)`);
  assert.equal(modelCheckText("preparing", { now, info }), `${t} に新しい版 (poop-overhead v2 (SHA-256 1dff294f35c9)) を見つけ、準備しています`);
  assert.equal(modelCheckText("ready", { now, info }), `${t} に新しい版 (poop-overhead v2 (SHA-256 1dff294f35c9)) を準備しました。次の検出から使います`);
  assert.equal(modelCheckText("switched", { now, info }), `${t} に新しい版 (poop-overhead v2 (SHA-256 1dff294f35c9)) に切り替えました`);
  assert.equal(modelCheckText("failed", { now, error: "404" }), `${t} に新しい版を読み込めませんでした。今の版で続けます (404)`);
  assert.equal(modelCheckText("unreachable", { now, error: "Failed to fetch" }), `${t} に確かめられませんでした。今の版で続けます (Failed to fetch)`);
  assert.equal(modelCheckText("server", { now }), `${t} にサーバーのモデルを確認`);
  assert.equal(modelCheckText("preparing", { now, info: {} }), `${t} に新しい版 (名前なし) を見つけ、準備しています`);
});

test("alertText: 選んだ動画はコマの再生位置で、カメラは時刻と「検出 / 通知」で書く", () => {
  const r = { notified: ["Poop"], videoTime: 6.9 };
  assert.equal(alertText(r, { fileVideo: true }),
    "🔔 動画の 0:06 で、通知の条件を満たしました (確認用なので送っていません): 💩 フン");
  const now = new Date(2026, 11, 2, 9, 5, 7);
  const t = now.toLocaleTimeString();
  assert.equal(alertText({ notified: ["Poop", "dog"], local: false }, { fileVideo: false, now }), `🔔 ${t} に通知: 💩 フン, dog`);
  assert.equal(alertText({ notified: ["Poop"], local: true }, { fileVideo: false, now }), `🔔 ${t} に検出: 💩 フン`);
});

test("fileVideoStateText・finishText: 動画の途中と終わりの文", () => {
  const stats = { frames: 25, detected: 21, notified: 1, firstNotifiedAt: 0.4 };
  assert.equal(fileVideoStateText(12.3, 24.1, stats), "動画を検出中 0:12 / 0:24 (送ったコマ 25・検出あり 21)");
  assert.equal(finishText(stats), "動画の終わり: 送ったコマ 25、検出あり 21、通知の条件を満たした 1 回 (最初は 0:00)");
  assert.equal(finishText({ frames: 3, detected: 0, notified: 0, firstNotifiedAt: null }),
    "動画の終わり: 送ったコマ 3、検出あり 0、通知の条件を満たした 0 回");
});

test("imageResultText・targetsText", () => {
  assert.equal(imageResultText([{ label: "Poop" }]), "画像から 💩 フンを 1 つ見つけました (通知・音は出しません)");
  assert.equal(imageResultText([]), "画像からは見つかりませんでした");
  assert.equal(targetsText({ target_classes: ["Poop"] }), "見つけるもの: 💩 フン");
  assert.equal(targetsText({ names: ["Home", "Poop"] }), "見つけるもの: Home, 💩 フン"); // 対象がなければ、全部の名前
  assert.equal(targetsText({ target_classes: [], names: [] }), "見つけるもの: すべて");
});

test("resultText: 見つけた数と、確かめた時刻 (動き続けていることが分かるように)", () => {
  const now = new Date(2026, 11, 2, 12, 34, 56);
  const t = now.toLocaleTimeString();
  assert.equal(resultText([{ label: "Poop" }], { now }), `💩 フンを 1 つ見つけています (${t})`);
  assert.equal(resultText([], { now }), `見つかっていません (${t} に確認)`);
  // 種類ごとに数える。英数字のクラス名は、助詞との間をあける
  assert.equal(resultText([{ label: "Poop" }, { label: "dog" }, { label: "Poop" }], { now }),
    `💩 フンを 2 つ、dog を 1 つ見つけています (${t})`);
  // 選んだ動画は、そのコマの再生位置
  assert.equal(resultText([], { fileVideo: true, videoTime: 72.4 }), "見つかっていません (動画の 1:12 に確認)");
});

test("どこで見張っているか: 場所ごとの文 (LINE に届くかも分かる)", () => {
  assert.equal(watchingText("server"), "🖥 サーバーで見張っています。サーバーの設定に応じて、LINE などにも知らせます");
  assert.equal(watchingText("phone"), "📱 このスマホの中で見張っています。音とバイブで知らせます (LINE には送りません)");
  assert.equal(watchingText("fallback"), "📱 サーバーにつながらず、このスマホの中で見張っています。LINE には送りません");
  assert.equal(reconnectingText(8), "🖥 サーバーにつなぎ直しています (8 秒後)。この間は見張っていません");
  assert.equal(idleText("server"), "停止中。開始すると、サーバーで見張ります");
  assert.equal(idleText("phone"), "停止中。開始すると、このスマホの中で見張ります (LINE には送りません)");
  assert.equal(idleText("fallback"), "停止中。サーバーにつながりません。開始すると、このスマホの中で見張ります");
  assert.equal(placeHintText("server"), "");
  assert.match(placeHintText("phone"), /サーバーがないため/);
  assert.match(placeHintText("fallback"), /サーバーにつながらないため/);
});

test("サーバーにつないだカメラ: このスマホの中で見張り、LINE には送らないことが分かる", () => {
  assert.equal(watchingText("relay"), "📷 サーバーのカメラの映像を、このスマホの中で見張っています。LINE には送りません");
  assert.equal(idleText("relay"), "停止中。開始すると、サーバーのカメラの映像を、このスマホの中で見張ります");
  assert.equal(placeholderText("server"), "「監視を開始」を押すと、サーバーにつないだカメラの映像が出ます");
  assert.equal(placeholderText("camera"), "「監視を開始」を押すとカメラが起動します");
});

test("サーバーにつないだカメラ: 受け取れないときの文 (種類ごと。次の間隔で取り直す)", () => {
  assert.equal(frameErrorText("starting"), "📷 サーバーのカメラの映像を待っています…");
  assert.equal(frameErrorText("stale"), "📷 サーバーのカメラの映像が届きません。カメラの電源や接続を確かめてください");
  assert.equal(frameErrorText("none"), NO_SERVER_CAMERA_TEXT);
  assert.equal(frameErrorText("token"), TOKEN_WRONG_TEXT);
  assert.equal(frameErrorText("decode"), "📷 サーバーのカメラの映像を読み込めません");
  assert.equal(frameErrorText("lost"), SERVER_LOST_TEXT);
  // 監視を始めるときに、カメラがない・トークンがない
  assert.equal(relayUnavailableText("token"), TOKEN_NEEDED_TEXT);
  assert.equal(relayUnavailableText("badToken"), TOKEN_WRONG_TEXT);
  assert.equal(relayUnavailableText("none"), NO_SERVER_CAMERA_TEXT);
  assert.equal(relayUnavailableText("noserver"), "このページにはサーバーがないため、サーバーのカメラは使えません");
  assert.equal(relayUnavailableText("down"), SERVER_LOST_TEXT);
});

test("sourceHintText: 選べない理由は、選んでいるときと、トークンで選べるときだけ出す", () => {
  // サーバーにつないだカメラを選んでいる
  assert.match(sourceHintText("ok", "server"), /このスマホの中で見張ります \(LINE には送りません\)/);
  assert.match(sourceHintText(null, "server"), /確かめています/);
  assert.match(sourceHintText("none", "server"), /カメラがつながっていないため/);
  assert.match(sourceHintText("noserver", "server"), /サーバーがないため/);
  assert.match(sourceHintText("down", "server"), /つながらないため/);
  // トークンを入れれば、カメラがあるか確かめられる
  assert.match(sourceHintText("token", "camera"), /使うには、アクセストークンが要ります/);
  assert.match(sourceHintText("badToken", "camera"), /アクセストークンが違うため/);
  // このスマホのカメラを選んでいて、Tapo などを使わない人には出さない
  for (const status of ["ok", null, "none", "noserver", "down"]) assert.equal(sourceHintText(status, "camera"), "");
});

test("状態の文は、専門用語を使わず、幅 360px の画面で 2 行に収まる長さ", () => {
  const texts = [
    watchingText("server"), watchingText("phone"), watchingText("fallback"), reconnectingText(30),
    idleText("server"), idleText("phone"), idleText("fallback"), CONNECTING_TEXT, PREPARING_TEXT,
    SERVER_LOST_TEXT, TOKEN_NEEDED_TEXT, MODEL_MISSING_TEXT,
    watchingText("relay"), idleText("relay"), RELAY_CHECKING_TEXT, TOKEN_WRONG_TEXT,
    ...["starting", "stale", "none", "token", "decode", "lost"].map(frameErrorText),
    ...["token", "badToken", "none", "noserver", "down"].map(relayUnavailableText),
  ];
  for (const t of texts) {
    assert.doesNotMatch(t, /WebSocket|HTTP|WebGPU|WebAssembly|推論|vendor|prepare_web|ONNX/, t);
    // 14px の文字で、1 行に全角 20 字ほど (幅 360px の画面。左右の余白と点を除く)。半角は 0.5 字と数える
    const width = [...t].reduce((w, c) => w + (/[\x20-\x7e]/.test(c) ? 0.5 : 1), 0);
    assert.ok(width <= 40, `${t} (${width} 字)`);
  }
});

test("foundText: 鳴らし始めたときの文 (カメラは時刻、選んだ動画は再生位置)", () => {
  const now = new Date(2026, 11, 2, 9, 5, 7);
  assert.equal(foundText(["Poop"], { fileVideo: false, now }), `🔔 ${now.toLocaleTimeString()} に見つけました: 💩 フン`);
  assert.equal(foundText(["Poop", "dog"], { fileVideo: true, videoTime: 72.4 }), "🔔 動画の 1:12 で見つけました: 💩 フン, dog");
});

test("stopAlarmText: 止めるボタンの文字 (「鳴らさない」ではバイブと画面の表示だけ)", () => {
  assert.equal(stopAlarmText("zundamon"), "🔕 音を止める");
  assert.equal(stopAlarmText("siren"), "🔕 音を止める");
  assert.equal(stopAlarmText("off"), "🔕 知らせを止める");
});

test("silencedText: 止めたあとの文 (同じフンが見えている間は鳴らさない)", () => {
  const now = new Date(2026, 11, 2, 9, 5, 7);
  assert.equal(silencedText({ fileVideo: false, now }),
    `🔕 ${now.toLocaleTimeString()} に止めました。同じフンが見えている間は、もう鳴らしません`);
  assert.equal(silencedText({ fileVideo: true, videoTime: 5 }),
    "🔕 動画の 0:05 で止めました。同じフンが見えている間は、もう鳴らしません");
});
