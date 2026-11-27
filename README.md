# poop-detector 🐶💩

ラズパイ + カメラで庭などを常時監視し、**犬のフンを検出したらスマホに通知**するアプリです。

```
カメラ (USB / Pi Camera) ─▶ YOLOv8n (ONNX Runtime) ─▶ 連続検出 & クールダウン判定
                                                         │
                                  画像保存 (ローカル / S3) ◀┤
                                                         ├─▶ LINE (Messaging API)
                                                         └─▶ Firebase Cloud Messaging
```

## 特長

- **ラズパイだけで推論**: YOLOv8 nano を ONNX にして ONNX Runtime (CPU) で動かす。PyTorch 不要。
- **通知しすぎない**: 数フレーム連続で検出したら通知し、同じクラスはクールダウン中に再通知しない。
- **モデル差し替えが簡単**: 初期状態は COCO の `dog` で代用。学習したフン検出モデルに
  `.env` の 2 行を変えるだけで切り替えられる (クラス名は ONNX のメタデータから自動取得)。
- **USB カメラとラズパイカメラモジュール (picamera2) の両対応**。
- systemd で自動起動・異常終了時の自動再起動。

## 必要なハードウェア

| 物 | 推奨 |
|---|---|
| 本体 | Raspberry Pi 5 (4GB 以上)。Pi 4 (4GB) でも動作可 |
| カメラ | Raspberry Pi Camera Module 3 (夜間も見るなら NoIR + IR ライト) / USB Web カメラ |
| ストレージ | microSD 32GB 以上 (A2 クラス) |
| 電源 | 公式電源 (Pi 5 は 27W USB-C) |

詳細は [docs/hardware.md](docs/hardware.md) 。

## 通知サービスについて (重要)

- **LINE Notify は 2025-03-31 に終了しました。** 本プロジェクトは代わりに
  **LINE Messaging API** (LINE 公式アカウント) の push / broadcast を使います。
  画像メッセージは公開 HTTPS URL が必要なため、画像を添付するには S3 設定が要ります
  (未設定ならテキストのみ)。無料プランの月間送信数の上限に注意してください。
- **FCM の旧 API (サーバーキー) は廃止済み**です。**HTTP v1 API** とサービスアカウント JSON を使います。
  受信側のスマホアプリ (FCM トークンの取得) は本リポジトリの範囲外です。

## セットアップ

### 1. モデルを用意する (PC で)

```bash
git clone git@github.com:hidezoh/poop-detector.git && cd poop-detector
python -m venv .venv && source .venv/bin/activate
pip install -e ".[training,dev]"
python training/export_onnx.py   # yolov8n.pt を取得し src/poop_detector/models/yolov8n.onnx を作る
```

### 2. ラズパイにインストール

ラズパイ OS の準備から書いた手順は [docs/setup-raspberry-pi.md](docs/setup-raspberry-pi.md) にあります。

```bash
# ラズパイ上で
git clone git@github.com:hidezoh/poop-detector.git ~/poop-detector
cd ~/poop-detector && ./scripts/install_on_pi.sh
# PC からモデルをコピー
scp src/poop_detector/models/yolov8n.onnx pi@raspberrypi.local:~/poop-detector/src/poop_detector/models/
```

### 3. 通知先を設定

`.env` を編集します (テンプレートは [.env.example](.env.example))。

- **LINE**: [LINE Developers](https://developers.line.biz/) でプロバイダーと Messaging API チャネルを作り、
  チャネルアクセストークン (長期) を `LINE_CHANNEL_ACCESS_TOKEN` に設定。公式アカウントを友だち追加する。
  特定の相手にだけ送るなら `LINE_TO` にユーザー ID (Basic settings の Your user ID) を設定。
- **FCM**: Firebase コンソール → プロジェクトの設定 → サービスアカウント → 新しい秘密鍵を生成し、
  `secrets/` に置いて `FCM_SERVICE_ACCOUNT_FILE` に指定。`FCM_PROJECT_ID` と
  `FCM_DEVICE_TOKENS` (または `FCM_TOPIC`) を設定。

### 4. 起動

```bash
./scripts/run_detector.sh --dry-run          # 通知を送らずログで確認
sudo systemctl start poop-detector           # 常駐
journalctl -u poop-detector -f               # ログ
```

## 使い方

```bash
poop-detector                                  # 常時監視 (カメラ)
poop-detector --dry-run                        # 通知しない
poop-detector --image sample.jpg --once        # 画像 1 枚で検出 → 通知テスト
```

主な設定 (`.env`):

| 変数 | 既定値 | 説明 |
|---|---|---|
| `CAMERA_BACKEND` | `opencv` | `opencv` (USB) / `picamera2` (カメラモジュール) |
| `MODEL_PATH` | `src/poop_detector/models/yolov8n.onnx` | ONNX モデル |
| `TARGET_CLASSES` | `["dog"]` | 通知対象クラス。学習後は `["poop"]` |
| `CONFIDENCE_THRESHOLD` | `0.5` | 信頼度の閾値 |
| `INPUT_SIZE` | `640` | 推論サイズ (エクスポート時と同じにする) |
| `DETECTION_INTERVAL_SEC` | `1.0` | 推論間隔 |
| `MIN_CONSECUTIVE_HITS` | `3` | 連続何回で通知するか |
| `COOLDOWN_SEC` | `600` | 同じクラスの再通知までの秒数 |

検出画像は `captures/YYYY-MM-DD/` に保存され、`STORAGE_MAX_FILES` 枚を超えると古い順に消えます。

## フン検出モデルを作る

[training/README.md](training/README.md) を参照してください (データ収集 → アノテーション → 学習 → ONNX 化)。

## 開発

```bash
pip install -e ".[dev]"
pytest
ruff check .
```

## ディレクトリ構成

```
src/poop_detector/   main.py (ループ) / camera.py / detector.py / storage.py / config.py / notify/
training/            学習・ONNX エクスポート
scripts/             ラズパイへのインストール・起動
systemd/             サービス定義
docs/                ハードウェア・ラズパイのセットアップ
```

## 今後

- FastAPI の通知サーバー (検出履歴の閲覧、画像の配信、通知先の管理)
- Raspberry Pi AI HAT+ (Hailo) による推論の高速化
- 検出した場所 (エリア) の指定 (ROI)

## ライセンス

未定 (private)。学習に使う ultralytics は AGPL-3.0 です。
