# poopcam — Claude Code 規約

ラズパイ + カメラで犬のフンを検出し、LINE / FCM でスマホに通知する Python アプリ。

## 構成

2 つのモードがあり、検出〜通知は `pipeline.DetectionPipeline` を共有する。

- `src/poopcam/pipeline.py` — 検出 → NotificationGate (連続検出・クールダウン、カメラごと) → 保存 → 通知
- `main.py` — ラズパイモードのメインループ (カメラから一定間隔で pipeline に渡す)
- `server.py` — スマホモードの FastAPI (`/api/detect`、`/ws/detect`、PWA の配信)。推論は `asyncio.to_thread`
- `web-camera/` — スマホ用 PWA (ビルドなしの素の HTML / JS)。静的ファイルを変えたら `sw.js` の VERSION を上げる
- `web-camera/detector.js` — ブラウザ内検出 (ONNX Runtime Web)。後処理は `detector.py` と同じ手順に保ち、
  変えたら `python tests/web/make_parity_fixture.py` で固定データを作り直して `node --test tests/web/detector.test.mjs`
- `scripts/prepare_web.py` — `web-camera/vendor/` (ONNX Runtime Web + モデル、Git 管理外) を作る
- `camera.py` — `Camera` プロトコル。OpenCV (USB) / picamera2 / RTSP (IP カメラ。URL のパスワードは `SecretStr`、ログは `mask_url`) / 画像ファイル / 録画 (`--video`。判定は動画の時刻で数える)
- `detector.py` — YOLOv8 ONNX 推論 (前処理 letterbox、後処理 + numpy NMS)。`TiledDetector` が範囲の切り出しとタイル分割をかぶせる
- `notify/` — `Notifier` プロトコル。`line.py` (Messaging API)、`fcm.py` (HTTP v1)
- `storage.py` — 画像のローカル保存 + 任意で S3 (署名付き URL)
- `config.py` — Pydantic Settings。設定は必ずここに追加し、`.env.example` も更新する
- `training/` — ultralytics での学習と ONNX エクスポート (PC 用。ラズパイ側から import しない)。
  `video_tiles.py` は固定カメラの動画からタイルの学習データを作る・評価する。映像・タイル画像は公開しない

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

## 開発コマンド

```bash
uv venv && uv pip install -e ".[dev]"   # または python -m venv .venv && pip install -e ".[dev]"
pytest                                  # テスト
ruff check .                            # lint
poopcam --image x.jpg --once --dry-run  # モデルを置いた状態での動作確認
poopcam-server --dry-run                # スマホモードのサーバー (http://localhost:8000)
```

## 規約

- Python 3.11+ (Raspberry Pi OS Bookworm 標準)。型ヒントを付ける。行長 100。
- コメント・ドキュメント・コミットメッセージは日本語。
- 新しい通知先は `notify/<name>.py` に `Notifier` を実装し、`main.build_notifiers` に登録、テストを追加する。
- 検出モデルの差し替えはコード変更なし (`MODEL_PATH` と `TARGET_CLASSES`) で済む状態を保つ。

## 引き継ぎ・参照

- 今の状態・次にやること・決めたことの理由: `docs/handoff.md`。競合調査: `docs/competitors.md`。Cloudflare での公開: `docs/deploy-cloudflare.md`
