# poopcam — エージェント向けの決まり

カメラ (ラズパイ・IP カメラ・古いスマホ) で犬のフンを検出し、LINE / FCM でスマホに通知する Python アプリ。
Claude Code (`CLAUDE.md` から読み込む) と Codex (PR のレビュー) で共通の決まり。毎回読み込まれるので、短く保つ。

**主役は、古いスマホのペットカメラ (PWA のブラウザ内検出。家のサーバーなし)** (2026-12-03〜、`docs/decisions.md` の 35)。
ラズパイモード・IP カメラ (Tapo)・`poopcam-server`・LINE / FCM は残して凍結する (動くように保ち、不具合の修正だけ)。
Tapo は別のリポジトリ (hidezoh/poopcam-ipcam) で開発を続ける。新しい機能は、古いスマホの PWA と Cloudflare Workers (`deploy/cloudflare/`) に足す。

## 構成

2 つのモードがあり、検出〜通知は `pipeline.DetectionPipeline` を共有する。

- `src/poopcam/pipeline.py` — 検出 → NotificationGate (連続検出・クールダウン、カメラごと) → 保存 → 通知
- `main.py` — ラズパイモードのメインループ (カメラから一定間隔で pipeline に渡す)
- `server.py` — スマホモードの FastAPI (`/api/detect`、`/ws/detect`、PWA の配信)。推論は `asyncio.to_thread`。
  PWA のブラウザ内検出には、サーバーが今使っているモデルを配る (`vendor/` のモデルは配らない。手元のモデルはトークンが要る)。
  背景のタスクは `create_app` の lifespan (`background`) に足す
- `relay.py` — `RTSP_URL` のカメラを、見ている人がいる間だけ読み、最新のコマを JPEG で配る (`/api/frame`)
- `web-camera/` — スマホ用 PWA (ビルドなしの素の HTML / JS)。静的ファイルを変えたら `sw.js` の VERSION を上げる
- `web-camera/detector.js` — ブラウザ内検出 (ONNX Runtime Web)。後処理とタイル分割は `detector.py` と同じ手順に保ち、
  変えたら `python tests/web/make_parity_fixture.py` で固定データを作り直して `node --test tests/web/detector.test.mjs`
- `web-camera/settings.js`・`format.js`・`geometry.js` — `app.js` から切り出した、状態を持たない部分 (設定・表示の文字列・
  画像の大きさと枠の位置の計算)。画面の部品に触らず、`tests/web/` でテストする。開始・停止・検出のループは `app.js` に置く
- `web-camera/alarm.js` — 検出したときの音を、見えている間鳴らし続ける・止める判定 (画面の部品に触らない。時計を差し替えてテストする)
- `web-camera/relay.js` — 設定の「映像」が「サーバーにつないだカメラ」のとき、`api/cameras`・`api/frame` からコマを受け取る
  (同じ番号のコマは検出しない。`fetch` を差し替えてテストする)
- `scripts/prepare_web.py` — `web-camera/vendor/` (ONNX Runtime Web + モデル、Git 管理外) を作る
- `models/latest.json` — 配る「最新のモデル」を決める一覧ファイル (PR で更新する)。読む処理は `model_manifest.py`、
  書式は `docs/publish-model.md`
- `model_update.py` — `MODEL_UPDATE=auto` のとき、一覧ファイルの最新のモデルを取得し、再起動せずに `pipeline.detector` を差し替える
- `camera.py` — `Camera` プロトコル。OpenCV (USB) / picamera2 / RTSP (IP カメラ。URL のパスワードは `SecretStr`、ログは `mask_url`) / 画像ファイル / 録画 (`--video`。判定は動画の時刻で数える)
- `detector.py` — YOLOv8 ONNX 推論 (前処理 letterbox、後処理 + numpy NMS)。`TiledDetector` が範囲の切り出しとタイル分割をかぶせる
- `notify/` — `Notifier` プロトコル。`line.py` (Messaging API)、`fcm.py` (HTTP v1)
- `storage.py` — 画像のローカル保存 + 任意で S3 (署名付き URL)
- `config.py` — Pydantic Settings。設定は必ずここに追加し、`.env.example` も更新する
- `deploy/cloudflare/` — 公開版の PWA (Cloudflare Workers) の `_headers`・`wrangler.jsonc` と、公開用のフォルダを作る
  `build-site.sh`。`main` で `.github/workflows/deploy-pwa.yml` が公開し直す (secret がなければ飛ばす)。
  公開版の確認は `scripts/check_pwa.py`。アカウントに紐づく URL を Actions のログに出さない
- `training/` — ultralytics での学習と ONNX エクスポート (PC 用。ラズパイ側から import しない)。
  `video_tiles.py` は固定カメラの動画からタイルの学習データを作る・評価する

## 守ること

- **ラズパイ側 (`src/`) に PyTorch / ultralytics を依存させない。** 推論は ONNX Runtime + numpy + OpenCV のみ。
- picamera2 はラズパイ専用。`PiCamera2Camera` の中でだけ import する (mac / CI で import エラーにしない)。
- **LINE Notify (終了済み) と FCM 旧 API (サーバーキー) は使わない。** Messaging API / FCM v1 を使う。
- 外部 API 呼び出しは `requests.Session` を注入できる形にし、テストは偽セッションで行う (実 API を叩かない)。
- 1 つの通知先の失敗で他の通知やメインループを止めない (`send_all`)。
- 秘密情報 (`.env`、`secrets/`、サービスアカウント JSON) と `*.onnx` (`poop.onnx` だけは例外) / `*.pt` / 学習画像 / `web-camera/vendor/` はコミットしない。
- ラズパイの CPU・SD カード容量が限られる前提で書く (間隔をあけた推論、画像の上限枚数)。
- サーバーは Cloudflare Tunnel で外部公開される前提。`/api/` 以下は `server.RequestGuard` が本文を読む前に
  `SERVER_API_TOKEN` と本文の大きさを確かめる (トークンなしで出す API は `PUBLIC_API_PATHS` に足す)。
  `camera_id` など外部から来る値は `sanitize_camera_id` などで無害化する。
- PWA は HTTPS (secure context) 前提。実行時に外部 CDN を読まない (ONNX Runtime Web は `vendor/` に固定ハッシュで置く)。
  古いスマホのブラウザで動く範囲で書く。
- **公開リポジトリ。** メールアドレス・アカウントに紐づく URL・ローカルの絶対パス・家の映像と、そこから作ったデータや
  モデルは、コミット・PR・Issue のどこにも書かない。ONNX を公開するときは `training/strip_onnx_metadata.py` でパスを消す。

## 開発コマンド

```bash
uv venv && uv pip install -e ".[dev]"   # または python -m venv .venv && pip install -e ".[dev]"
pytest                                  # テスト
ruff check .                            # lint
node --test tests/web/*.test.mjs       # ブラウザ内検出の後処理・タイル分割、検出したときの音と鳴らし続ける判定
poopcam --image x.jpg --once --dry-run  # モデルを置いた状態での動作確認
poopcam-server --dry-run                # スマホモードのサーバー (http://localhost:8000)
```

CI (`.github/workflows/ci.yml`) が PR ごとに上の 3 つ (ruff・pytest・node) を動かし、スキップしたテストがあると失敗にする。
Python と Node の準備・版は `.github/actions/` にまとめてある。

## 規約

- Python 3.11+ (Raspberry Pi OS Bookworm 標準)。型ヒントを付ける。行長 100。
- コメント・ドキュメント・コミットメッセージ・PR・Issue は日本語。コミットは `種別: 要約` で、目的ごとに分ける。
- 新しい通知先は `notify/<name>.py` に `Notifier` を実装し、`main.build_notifiers` に登録、テストを追加する。
- 検出モデルの差し替えはコード変更なし (`MODEL_PATH` と `TARGET_CLASSES`) で済む状態を保つ。

## 作業の進め方

- 不具合は、直す前のコードで再現してから直し、直したあとと比べる。ブラウザは Playwright で確かめる (カメラは canvas の映像で代用)。
- PR は `main` に対して作り、`main` へ直接 push しない。前の PR の上に作るときは下書きにし、前の PR のマージ直後に
  ベースを `main` に替える (積んだ PR の修正が `main` に入らなかったことがある)。
- PR を出したら、Codex のレビュー (PR を開くと自動。push 後は `@codex review` とコメントして頼む) を見張る。指摘は、
  再現 → 修正 → 指摘ごとに返信 → `@codex review`。未対応の指摘があるうちは「マージできる」と言わない
  (GitHub の MERGEABLE は、衝突がないことしか表さない)。
- 複数のファイルにまたがるリファクタリングは、先に計画 (どのファイルを、どの順で変えるか、各段階で何を確かめるか、
  戻し方) を出して、承認を得てから着手する。Claude Code では `/refactor-plan` で作る (出典は `NOTICE.md`)。
  既存のテスト (`pytest`・`node --test tests/web/*.test.mjs`) が通ることを、各段階で確かめる。
- 次にやることは GitHub の Issue に、決めたことの理由と計測の記録は `docs/decisions.md` に書く。ここには書かない。

## 参照

- 決めたことと理由・計測の記録: `docs/decisions.md`。次にやること: GitHub の Issue
- 学習・追加学習・評価: `training/README.md`。モデルの公開: `docs/publish-model.md`
- 競合調査: `docs/competitors.md`。Cloudflare での公開: `docs/deploy-cloudflare.md`。検出サーバーを置く場所 (クラウドの候補): `docs/hosting.md`
