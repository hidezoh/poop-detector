# poopcam 🐶💩

> 旧名は poop-detector です (2026-11-30 に改名)。古いリポジトリの URL は GitHub がこちらへ転送します。

**使っていない古いスマホを、犬のフンを見つけるペットカメラにする**アプリです。
スマホのブラウザで開くだけ (PWA、アプリのインストール不要) で、AI がスマホの中でフンを探し、
見つけたら音とバイブで知らせます ([サーバーなしで、ブラウザだけで検出する](#サーバーなしでブラウザだけで検出する))。

これから、ペットカメラとして次の機能を足していきます (2026-12-03 に方向を決めた。`docs/decisions.md` の 35)。

- 外のスマホから、家のスマホの映像を見る (WebRTC、#59)
- 見つけたことを、外のスマホに通知で知らせる (Web Push、#60)
- 外のスマホから、家のスマホに声を届ける (#61)
- 見つけた場面を残して、あとから見返す (#62)

> **ラズパイモード・IP カメラ (Tapo など)・家のサーバー (`poopcam-server`)・LINE / FCM の通知は、今のまま使えますが、
> 新しい機能は足しません (不具合の修正だけ)。** IP カメラ (Tapo) は、別のリポジトリ
> [hidezoh/poopcam-ipcam](https://github.com/hidezoh/poopcam-ipcam) で開発を続けます。

今ある使い方は次の 3 通りです。

| 使い方 | カメラ | 推論する場所 | 向いている人 |
|---|---|---|---|
| **スマホだけ** (主役) | 使っていない古いスマホのブラウザ | そのスマホ (ブラウザの中) | 部品もサーバーも用意せずに使いたい |
| **スマホモード** (凍結) | 使っていない古いスマホのブラウザ | 家の PC / ラズパイ (FastAPI サーバー) | LINE などに通知したい |
| **ラズパイモード** (凍結) | ラズパイ + カメラモジュール / USB カメラ | ラズパイ | 屋外に常設したい |

```
[ラズパイモード]
カメラ (USB / Pi Camera) ──────────────▶ YOLOv8n (ONNX Runtime) ─▶ 連続検出 & クールダウン判定
                                              ▲                        │
[スマホモード]                                │       画像保存 (ローカル / S3) ◀┤
古いスマホ (PWA) ─ HTTPS ─▶ Cloudflare Tunnel ─▶ FastAPI                 ├─▶ LINE (Messaging API)
   ▲ 検出結果をオーバーレイ表示 ◀──────────────┘                         └─▶ Firebase Cloud Messaging
```

## 特長

- **ラズパイだけで推論**: YOLOv8 nano を ONNX にして ONNX Runtime (CPU) で動かす。PyTorch 不要。
- **通知しすぎない**: 数フレーム連続で検出したら通知し、同じクラスはクールダウン中に再通知しない。
- **最新のモデルに、再起動せずに切り替わる**: テンプレートの `.env` (`MODEL_UPDATE=auto`) なら、同梱のフン検出モデルで
  動き出し、一覧ファイル (`models/latest.json`) の最新のモデルを取得して切り替える (1 日 1 回確かめる)。
- **モデル差し替えが簡単**: 自分で学習したモデルも、`.env` の 2 行を変えるだけで切り替えられる
  (クラス名は ONNX のメタデータから自動取得)。
- **USB カメラ・ラズパイカメラモジュール (picamera2)・IP カメラ (RTSP。Tapo など) に対応**。
  高解像度の映像は、検出する範囲を絞ってタイルに分けると、小さなフンを見つけやすくなります。
- **古いスマホをカメラにできる**: ブラウザで URL を開くだけ (アプリのインストール不要、PWA)。
- systemd で自動起動・異常終了時の自動再起動。

## 必要なハードウェア

**ラズパイモード**: Raspberry Pi 5 (4GB 以上)、Camera Module 3 か USB カメラ、microSD 32GB 以上、
公式電源、Active Cooler。

**スマホモード**: 古いスマホ (最新の Chrome が入る Android 8 以降か、iOS 16.4 以降の iPhone が目安)、充電器、
スマホスタンド。加えて、サーバーを動かす常時起動の PC・Mac・ラズパイのどれか 1 台。

詳細と比較は [docs/hardware.md](docs/hardware.md) 。

## 通知サービスについて (重要)

- **LINE Notify は 2025-03-31 に終了しました。** 本プロジェクトは代わりに
  **LINE Messaging API** (LINE 公式アカウント) の push / broadcast を使います。
  画像メッセージは公開 HTTPS URL が必要なため、画像を添付するには S3 設定が要ります
  (未設定ならテキストのみ)。無料プランの月間送信数の上限に注意してください。
- **FCM の旧 API (サーバーキー) は廃止済み**です。**HTTP v1 API** とサービスアカウント JSON を使います。
  受信側のスマホアプリ (FCM トークンの取得) は本リポジトリの範囲外です。

## セットアップ

### 1. モデルを用意する (PC で)

**テンプレートの `.env` ([.env.example](.env.example)) のままなら、この手順は要りません。** 次の設定になっていて、
リポジトリに入っている同梱のフン検出モデル `src/poopcam/models/poop.onnx` で動き出し、起動したあと、
一覧ファイル [`models/latest.json`](models/latest.json) の最新のモデル (今は poop-overhead v1) を取得して、
再起動せずに切り替えます (下の「モデルの自動更新」)。クラス名は大文字・小文字を区別します
(`Home` は通知の対象にしません)。

```dotenv
MODEL_PATH=src/poopcam/models/poop.onnx
TARGET_CLASSES=["Poop"]
MODEL_UPDATE=auto
```

**版を固定したいとき** (`MODEL_UPDATE=off`) は、モデルを自分で取得して `MODEL_PATH` に書きます。
高い所に置いた 4K のカメラ (Tapo など) 向けに追加学習したモデル `poop-overhead.onnx` は、
[GitHub の Releases](https://github.com/hidezoh/poopcam/releases/tag/poop-overhead-v1) にあります
(モデルカードも同じページにあります)。一般の写真でも、同梱の `poop.onnx` と同じくらい見つけます。
どの版が最新かは、一覧ファイルに書いてあります
(`url`・`sha256`・`names`。書式は [docs/publish-model.md](docs/publish-model.md) の「一覧ファイル」)。
下の例は、今の最新の poop-overhead v1 です。

```bash
curl -L -o src/poopcam/models/poop-overhead.onnx \
    https://github.com/hidezoh/poopcam/releases/download/poop-overhead-v1/poop-overhead.onnx
shasum -a 256 src/poopcam/models/poop-overhead.onnx
# models/latest.json の sha256 (1dff294f35c97038045c41cd033d449bac20258c53ffbabbf7d9c5a1b80f18a5) と同じこと
```

```dotenv
MODEL_PATH=src/poopcam/models/poop-overhead.onnx
TARGET_CLASSES=["Poop"]
MODEL_UPDATE=off
DETECT_TILE_COLS=4   # 4K の映像はタイルに分けて検出する (3x2 でも可)
DETECT_TILE_ROWS=2
```

COCO の `dog` で代用するとき (`.env` に書かなかったときの既定。`MODEL_PATH=src/poopcam/models/yolov8n.onnx`・
`TARGET_CLASSES=["dog"]`・`MODEL_UPDATE=off`) は、`yolov8n.onnx` を作ります (ultralytics が要るので PC で行います)。

```bash
git clone git@github.com:hidezoh/poopcam.git && cd poopcam
python -m venv .venv && source .venv/bin/activate
pip install -e ".[training,dev]"
python training/export_onnx.py   # yolov8n.pt を取得し src/poopcam/models/yolov8n.onnx を作る
```

### 2. ラズパイにインストール

ラズパイ OS の準備から書いた手順は [docs/setup-raspberry-pi.md](docs/setup-raspberry-pi.md) にあります。

```bash
# ラズパイ上で
git clone git@github.com:hidezoh/poopcam.git ~/poopcam
cd ~/poopcam && ./scripts/install_on_pi.sh
# yolov8n.onnx を使う場合だけ、PC からコピーする
# (同梱の poop.onnx は clone で入っている。テンプレートの .env なら、最新のモデルも自動で取得する)
scp src/poopcam/models/yolov8n.onnx pi@raspberrypi.local:~/poopcam/src/poopcam/models/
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
sudo systemctl start poopcam                 # 常駐
journalctl -u poopcam -f                     # ログ
```

## 使い方

```bash
poopcam                                # 常時監視 (カメラ)
poopcam --dry-run                      # 通知しない
poopcam --image sample.jpg --once      # 画像 1 枚で検出 → 通知テスト
poopcam --video rec.mp4 --dry-run      # 録画をカメラの代わりに流して確かめる
```

`--video` は、録画を待たずに流し、`DETECTION_INTERVAL_SEC` ごとのコマを処理します。連続検出 (`MIN_CONSECUTIVE_HITS`) と
クールダウンは、動画の時刻で数えるので、本物のカメラで動かしたときと同じ判定になります。最後に、処理したコマ・検出したコマ・
通知の回数を出し、通知したときは、動画の何秒の時点かもログに出します。設定 (しきい値・タイル・連続検出の回数) を、
録画で試してから本番に使えます。

主な設定 (`.env`):

| 変数 | 既定値 | 説明 |
|---|---|---|
| `CAMERA_BACKEND` | `opencv` | `opencv` (USB) / `picamera2` (カメラモジュール) / `rtsp` (IP カメラ) |
| `RTSP_URL` | (なし) | `CAMERA_BACKEND=rtsp` のときの URL (パスワードが入る)。設定すると `poopcam-server` も映像を配る。下の「IP カメラ」を参照 |
| `MODEL_PATH` | `src/poopcam/models/yolov8n.onnx` | ONNX モデル (テンプレートの `.env` は、同梱の `poop.onnx`) |
| `TARGET_CLASSES` | `["dog"]` | 通知対象クラス (大文字・小文字を区別)。同梱の `poop.onnx` なら `["Poop"]` (テンプレートの `.env` の値) |
| `MODEL_UPDATE` | `off` | `auto` なら、一覧ファイルの最新のモデルを取得し、再起動せずに切り替える (テンプレートの `.env` の値)。`off` は `MODEL_PATH` だけを使う。下の「モデルの自動更新」 |
| `MODEL_UPDATE_INTERVAL_SEC` | `86400` | 一覧ファイルを確かめる間隔 (秒、60 以上) |
| `MODEL_UPDATE_DIR` | `src/poopcam/models` | 取得したモデル (`<名前>-v<版>.onnx`) の置き場所 |
| `CONFIDENCE_THRESHOLD` | `0.5` | 信頼度の閾値 |
| `INPUT_SIZE` | `640` | 推論サイズ (エクスポート時と同じにする) |
| `DETECT_ROI` | (画像全体) | 検出する範囲 `[左, 上, 右, 下]` (0〜1 の割合) |
| `DETECT_TILE_COLS` / `DETECT_TILE_ROWS` | `1` / `1` | 範囲を分けるタイルの列数 / 行数 (推論がタイルの数だけ増える) |
| `DETECT_TILE_OVERLAP` | `0.2` | 隣り合うタイルの重なり |
| `DETECT_TILE_FULL` | `true` | タイルに分けるときに、範囲全体も 1 回推論する (境目で切れる大きなフンも見つかる。推論が 1 回増える) |
| `DETECTION_INTERVAL_SEC` | `1.0` | 推論間隔 |
| `MIN_CONSECUTIVE_HITS` | `1` | 連続何回で通知するか (1 は見つけたらすぐ。誤検出が多ければ 2〜3) |
| `COOLDOWN_SEC` | `600` | 同じクラスの再通知までの秒数 |
| `NOTIFY_MIN_INTERVAL_SEC` | `60` | カメラをまたいだ全体の最小通知間隔 |

検出画像は `captures/YYYY-MM-DD/` に保存され、`STORAGE_MAX_FILES` 枚を超えると古い順に消えます。

### モデルの自動更新 (`MODEL_UPDATE=auto`)

ラズパイモード (`poopcam`) とスマホモードのサーバー (`poopcam-server`) は、起動時と 1 日ごと (`MODEL_UPDATE_INTERVAL_SEC`) に、
リポジトリの一覧ファイル (`https://raw.githubusercontent.com/hidezoh/poopcam/main/models/latest.json` 。GitHub の API は使いません) を確かめます。
新しい版があれば、GitHub の Releases から取得して SHA-256 と大きさを確かめ、再起動せずに切り替えます
(検出を止めずに、裏で準備してから差し替えます)。

- 起動したときは、前に取得したモデル (なければ `MODEL_PATH`) で動き出します。ネットワークがなくても動き出し、次に確かめるときに取り直します。
- 取得できない・ハッシュが違う・`TARGET_CLASSES` のクラスがないモデルには切り替えず、今のモデルで検出を続けます (ログに警告を出します)。
  例えば `["dog"]` のままだと、フンのモデルには切り替わりません。
- タイルの分け方 (`DETECT_ROI`・`DETECT_TILE_*`) は `.env` の値を使います。モデルが勧める分け方 (poop-overhead は 4x2) は、ログに出します。
- 取得したモデルは `MODEL_UPDATE_DIR` に置き、今の版と 1 つ前の版だけを残します (手で置いたモデルは消しません)。
- 使っているモデルの名前・版・表示名は、ログと `/api/health` の `model` で分かります。PWA の画面にも
  「使っている AI: 高い所に置いたカメラ向け (第 1 版)」のように出ます。
- PWA で「このスマホ」で見張るときも、サーバーが今使っているモデルを使います (下の「サーバーなしで、ブラウザだけで検出する」)。
  サーバーが切り替えたら、PWA も次に確かめたとき (監視を始めるときと 1 時間ごと) に追いつきます。
- 版を固定したいときは `MODEL_UPDATE=off` にします (`MODEL_PATH` のモデルだけを使います)。
- 一覧ファイルを確かめ続けるのは、カメラで監視しているときだけです (`--image`・`--video`・`--once` では、起動時のモデルを使い続けます)。

### IP カメラ (Tapo など) を使う

RTSP で映像を読めるカメラなら、そのまま使えます。Tapo の場合:

1. Tapo アプリで、カメラの設定の「カメラのアカウント」(詳細設定の中。メニューの名前は機種やアプリの版で違うことがあります) に、ユーザー名とパスワードを作ります。
2. `.env` に、次のように書きます。`stream1` が高画質、`stream2` が低画質です。カメラの IP アドレスは、ルーターかアプリで確かめます。
   ```dotenv
   CAMERA_BACKEND=rtsp
   RTSP_URL=rtsp://ユーザー名:パスワード@192.168.0.10:554/stream1
   ```
3. RTSP は、カメラと同じネットワークの中だけで使ってください (ルーターでポートを転送して、インターネットに出さない)。

**スマホモードのサーバー (`poopcam-server`) から、映像をブラウザに配る**: ブラウザは RTSP を直接受け取れないので、
`RTSP_URL` を設定した `poopcam-server` が、最新のコマを JPEG にして配ります (`GET /api/frame`)。
PWA の設定の「映像」で「サーバーにつないだカメラ (Tapo など)」を選ぶと、この映像を、スマホのブラウザの中で検出します
(下の「PWA で、サーバーにつないだカメラの映像を見張る」)。

```dotenv
RTSP_URL=rtsp://ユーザー名:パスワード@192.168.0.10:554/stream1
SERVER_API_TOKEN=...          # /api/frame・/api/cameras に要る
FRAME_JPEG_QUALITY=85         # 配る JPEG の画質 (1〜100)。下げると通信量が減る
```

```bash
poopcam-server --dry-run
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/api/cameras   # つないだカメラの一覧
curl -D - -o frame.jpg -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/api/frame
poopcam-server --dry-run --video rec.mp4    # カメラの代わりに、録画を繰り返し流して配る (確かめる用)
```

- **見ている人がいる間だけ、カメラを読みます。** 最初の `/api/frame` でつなぎ、90 秒要求がなければ閉じます
  (4K の H.265 を解き続けるのは重いため)。つないだ直後は、映像が届くまで 503 (`"reason": "starting"`) を返します。
  映像が 15 秒以上届かないとき (カメラにつながらない) も 503 (`"reason": "stale"`) です。
- ヘッダー `X-Frame-Seq` はコマの番号で、新しいコマが届くまでは同じ番号・同じ JPEG を返します。同じ番号のコマは
  検出し直さないでください (同じ 1 コマを「続けて見つけた」と数えて、誤って通知しないため)。`X-Frame-Age` は、
  コマが届いてからの秒数です。
- **Cloudflare Tunnel を通して開くと、映像のコマが家の外 (Cloudflare) を往復します。** スマホが同じ LAN にいても同じです。
  4K の JPEG は 1 コマ約 1.2MB なので、3 秒ごとに 1 台で、1 時間に約 1.4GB になります
  ([docs/decisions.md](docs/decisions.md) の「サーバーから配る映像の通信量」)。
- Tapo の RTSP は、同時につなげる数に上限があります。同じマシンでラズパイモード (`poopcam`) と `poopcam-server` の
  両方を動かすと、2 本つながります。
- RTSP の URL のパスワードは、ログに出しません (スキームとホスト:ポートだけを出します)。

**PWA で、サーバーにつないだカメラの映像を見張る**:

1. `poopcam-server` が配る PWA を開き、「設定」の「アクセストークン」に `SERVER_API_TOKEN` を入れます
   (`#token=...` を付けた URL で開いてもかまいません。下の「スマホで開く」)。
2. 「設定」の「映像」で「サーバーにつないだカメラ (Tapo など)」を選んで保存し、「監視を開始」を押します。
   サーバーにカメラがつながっているとき (`/api/cameras`) だけ選べます。カメラの許可は求めません。
3. 送信間隔 (既定 3 秒) ごとに、サーバーから 1 コマ受け取って画面に出し、**このスマホの中で**検出します。
   タイル分割は「詳しい設定」の値 (既定 4x2 + 全体) を使います。枠・音 (見えている間は鳴らし続ける)・状態の表示は、
   スマホのカメラで見張るときと同じです。状態の欄には「📷 サーバーのカメラの映像を、このスマホの中で見張っています。
   LINE には送りません」と出ます。
   - **LINE / FCM には通知しません** (ブラウザの中で検出するため)。LINE に送りたいときは、ラズパイモード
     (`CAMERA_BACKEND=rtsp` の `poopcam`) で見張ります。
   - 「見張る場所」と「カメラ」(前面・背面) の設定は使いません (設定の画面で薄く表示します)。
   - 同じ番号のコマ (`X-Frame-Seq`) は、検出し直しません (残りの受け取りもやめます)。
   - 始めた直後は、サーバーがカメラにつなぐ間「映像を待っています」と出ます。20 秒たっても映像が届かないとき、
     映像が 15 秒以上止まったときは「映像が届きません。カメラの電源や接続を確かめてください」と出ます
     (そのまま取り直し続けます)。
4. 「画像・動画を選んで検出」は、「映像」の設定によらず、「見張る場所」の設定で検出します。

- **LAN の中で http で開いてもかまいません** (`http://<サーバーの LAN の IP>:8000`。`SERVER_HOST=0.0.0.0` と
  `SERVER_API_TOKEN` が要ります)。スマホのカメラと違ってカメラの許可が要らないので、HTTPS でなくても見張れて、
  映像が家の外に出ません。ただし、WebGPU・複数スレッドの WebAssembly・画面を消さない機能 (Wake Lock)・
  画面のファイルを端末に残す機能 (Service Worker) は使えません。4K の映像を 4x2 + 全体で検出すると、Mac (Apple M3) の
  Chromium で 1 コマ約 1.8 秒かかりました (HTTPS では約 0.5 秒)。古いスマホでは、その数倍かかる見込みです。
  検出が送信間隔より長くかかるときは、前の検出が終わるまで、次のコマを取りません。端末の自動ロックはオフにします。

**高解像度の映像で、小さなフンが見つからないとき**: 画像全体をモデルの入力 (640px) に縮めると、4K の映像の中のフンは数十 px になります。同梱モデルの学習データのフンは、640px に換算して中央値が約 86px なので、小さすぎて見つかりません。床の部分だけを切り出して、タイルに分けると、元の解像度に近い大きさで検出できます。

```dotenv
DETECT_ROI=[0.17, 0.0, 0.98, 0.93]   # 映像の左の黒いマット・時刻・ロゴを除く例
DETECT_TILE_COLS=3
DETECT_TILE_ROWS=2
```

- 推論はタイルの数 (この例では 6) だけ増えます。Mac (Apple シリコン) では、6 タイルで約 230 ms でした。ラズパイでは未測定なので、`DETECTION_INTERVAL_SEC` は余裕をもって決めてください。
- タイルに分けるときは、範囲全体も 1 回推論します (`DETECT_TILE_FULL=true`。既定)。タイルの境目で切れる大きなフン (近くで撮ったもの) も見つかります。推論は 1 回増えるので、ラズパイの CPU を節約したいときは `false` にします。
- 4K (HEVC) の映像を読むのも重い処理です。ラズパイでの動作は未確認です。
- 範囲 (`DETECT_ROI`) は、自分の映像を見て決めてください。範囲の外のものは検出されません。
- 見た目がかなり違うフン (細くて黒い・緑がかった柔らかいものなど) は、同梱モデルでは見つからないことがあります。高い所に置いた 4K のカメラ向けに追加学習したモデル (上の「1. モデルを用意する」の `poop-overhead.onnx`) を使うか、自分の映像で追加学習すると改善します ([training/README.md](training/README.md))。

## 古いスマホを使う方法 (スマホモード)

使わなくなったスマホを窓際などに置いてカメラにします。スマホは**ブラウザで URL を開くだけ**です。
推論は家の PC / Mac / ラズパイで動かす FastAPI サーバー (`poopcam-server`) が行い、
検出したら LINE / FCM に通知します。

### 1. サーバーを起動する (PC / Mac / ラズパイ)

```bash
pip install -e ".[server]"
cp .env.example .env                    # LINE / FCM と SERVER_API_TOKEN を設定 (モデルは同梱のものと自動更新)
openssl rand -hex 24                    # SERVER_API_TOKEN に使う値を作る
poopcam-server                          # http://127.0.0.1:8000 で起動 (--dry-run で通知なし)
```

家にサーバーを置けないときのクラウドの候補と費用は [docs/hosting.md](docs/hosting.md) にまとめています。

既定ではこのマシンからしか接続できません (Cloudflare Tunnel はこのマシンから localhost に接続するので、これで動きます)。
`SERVER_HOST=0.0.0.0` などで外から届くようにする場合は、`SERVER_API_TOKEN` を設定しないと起動しません。

### 2. HTTPS で公開する (Cloudflare Tunnel)

スマホのブラウザがカメラを使えるのは **HTTPS のページだけ**です (`http://192.168.x.x` では動きません)。
[Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/) を使うと、
ルーターの設定や証明書なしでローカルのサーバーを HTTPS で公開できます。

```bash
brew install cloudflared                # Mac。ラズパイ・Linux は公式のパッケージを使う
cloudflared tunnel --url http://localhost:8000
# → https://xxxx-xxxx.trycloudflare.com のような URL が表示される
```

- 上の「Quick Tunnel」はアカウント不要で手軽ですが、**起動するたびに URL が変わります**。常用するなら
  Cloudflare アカウントと自分のドメインで名前付きトンネル (`cloudflared tunnel create`) を作ると URL が固定されます。
- 公開 URL は誰でもアクセスできるので、**`SERVER_API_TOKEN` を必ず設定**してください。
  さらに絞るなら Cloudflare Access (メール認証など) を前段に置きます。
- WebSocket もそのまま Tunnel を通ります。

### 3. スマホで開く

1. スマホのブラウザで `https://<公開URL>/#token=<SERVER_API_TOKEN>&camera=garden` を開く。
   トークンとカメラ名は端末に保存され、URL からは消えます (次回からは `https://<公開URL>/` だけで OK)。
   `#` 以降はサーバーに送られないので、トークンがアクセスログに残りません。
2. 「監視を開始」→ カメラの使用を許可。検出結果が映像に枠で重なって表示されます。
   映像の下の状態の欄に、**どこで見張っているか** (🖥 サーバー / 📱 このスマホの中) と、LINE などに知らせるかが出ます。
   サーバーにつながらないときは、このスマホの中に切り替えて見張り、そう表示します (LINE には送りません)。
   その下の行は「見つかっていません (12:34:56 に確認)」「💩 フンを 1 つ見つけています」のように、確かめるたびに変わります。
   その下に「使っている AI: 高い所に置いたカメラ向け (第 1 版)」のように、どの AI で見張っているかが出ます
   (一覧ファイルにない手元のモデルは「手元で用意した AI を使っています」。新しい版に切り替わると、表示も変わります)。
   「詳しく」を開くと、通信の方式 (WebSocket / HTTP)・実行環境 (WebGPU / WebAssembly)・タイル・推論と往復の時間・
   モデル (名前・版。このスマホで見張るときは SHA-256 の先頭も)・新しい版を最後に確かめた結果が見られます。
   開いているかは、端末に覚えます。
3. ホーム画面に追加 (Android: メニュー →「ホーム画面に追加」/ iOS: 共有 →「ホーム画面に追加」) すると
   アプリのように全画面で開けます。
4. 「設定」で送信間隔 (既定 3 秒)、見張る場所 (「サーバー」(LINE などにも通知) / 「このスマホ」(サーバー不要。音とバイブだけ))、
   前面・背面カメラを変えられます。WebSocket / HTTP・送信画像の長辺・このスマホで見張るときの実行環境とタイル分割は、
   「詳しい設定」の中にあります (ふだんは変えなくて大丈夫です)。
   サーバーに IP カメラ (Tapo など) をつないでいれば、「映像」で「サーバーにつないだカメラ」を選び、その映像を
   このスマホの中で見張れます (上の「IP カメラ (Tapo など) を使う」。LINE には送りません)。
   フンを見つけたときにスマホで鳴らす音も選べます (既定はずんだもんの「うんち！」。ほかに「うんちなのだ！」・
   サイレン・目覚まし・ピピッ・鳴らさない)。「音を試す」で、保存する前に聞けます。
   iPhone (Safari 16.4 以降) は、消音モードでも鳴らします。
   音とバイブは、**フンが見えている間、鳴らし続けます**。見えなくなって 10 秒たつ (送信間隔が長いときは、その 3 回分)
   か、画面の下の「音を止める」を押すと止まります。止めたあとは、同じフンが見えている間は鳴らさず、片付けて見えなく
   なってから次のフンを見つけたら、また鳴らします。サーバーで検出しているときも、LINE / FCM の通知 (同じ種類は
   10 分あける) とは別に、スマホの側で見えているかを判定して鳴らします。床の模様などを見つけ続けると (誤検出)、
   止めるまで鳴ります。
5. 「画像・動画を選んで検出」で、カメラの代わりに、写真や録画 (IP カメラの録画など) を試せます。通知は送りません。
   - 動画は再生しながら、送信間隔ごとのコマをサーバーで検出し、枠を重ねて表示します。サーバーの既定と同じく、
     1 回見つけたら「通知の条件を満たした」と、動画の何秒の時点かを表示します。終わったら、送ったコマ・
     検出したコマ・条件を満たした回数をまとめて出します。音も、カメラと同じく見えている間は鳴らし続けます
     (見えなくなったかは動画の再生位置で数え、動画が終わったら止めます)。
   - 「詳しい設定」の「送信画像の長辺」が「自動」(既定) なら、選んだ画像・動画は縮めずに、元の大きさ (長辺 3840 まで) で送ります。
     縮めると小さなフンを見落とすことがあります (Tapo のアプリの画面写真は、1920 に縮めると見落とし、元の大きさなら
     見つかりました)。4K の録画は 1 コマ 1.2MB ほどになります。モバイル回線では 1920 にすると、3 分の 1 ほど (約 430KB) になります。
     サーバーが受け取れる大きさ (`MAX_UPLOAD_BYTES`) を超えそうなときは、縮めて送り直します。
   - 小さなフンを確かめるときは、サーバーにタイル分割 (`DETECT_TILE_COLS` / `DETECT_TILE_ROWS`) を設定します
     (Tapo の 4K の録画と画面写真では、4x2 で両方見つかりました)。
   - 動画が再生できるかは、端末とブラウザによります (iPhone は HEVC の録画も再生できます)。

### スマホを常時カメラにするときの注意

- **画面を点けたまま、ブラウザを前面にしておく**必要があります (バックグラウンドではカメラが止まる)。
  対応端末では Wake Lock で画面の消灯を防ぎますが、端末の「自動ロック」もオフにしておくと確実です。
- 充電しっぱなしになるので、バッテリーの膨張に注意 (充電上限 80% の設定があれば有効に)。
- 複数台使うときはカメラ名を変えると、通知に `[garden]` のように表示され、クールダウンも別々に数えます。
  ただし通知の連投を防ぐため、カメラをまたいで `NOTIFY_MIN_INTERVAL_SEC` (既定 60 秒) は次の通知を送りません
  (保留されたカメラは、間隔が明けた直後に検出が続いていれば通知されます)。

### サーバーなしで、ブラウザだけで検出する

スマホのブラウザの中だけで検出することもできます。サーバーも Cloudflare Tunnel も要らず、
**映像が端末の外に出ません**。ONNX Runtime Web でモデルを動かし、GPU が使える端末は WebGPU、
それ以外は WebAssembly (CPU) を自動で選びます。

```bash
python scripts/prepare_web.py      # web-camera/vendor/ に ONNX Runtime Web とモデルを置く (約 45MB、Git 管理外)
# モデルは、一覧ファイル models/latest.json の版 (今は poop-overhead v1) を Releases から取得し、ハッシュを確かめて、
# vendor/models/<名前>-v<版>.onnx に置く (vendor/model.json の url が指す。前の版は消す)。
# 手元で静的に配って試すだけなら --model src/poopcam/models/poop.onnx (公開用のフォルダには入れられません)
```

- **サーバーありで開くとき**: 設定の「見張る場所」を「このスマホ」にします。サーバーは、`vendor/` のうち
  ONNX Runtime Web だけを使い、モデルは**サーバーが今使っているもの**を配ります (サーバーで検出しても、このスマホで
  検出しても同じモデルになります)。
  - 一覧ファイルの版 (公開済み) なら、トークンなしで配ります (`/vendor/models/<名前>-v<版>.onnx`)。
  - 一覧ファイルにない手元のモデル (`MODEL_PATH`) は、家の映像から作った非公開のモデルのことがあるので、
    `/api/model/` の下で、ほかの API と同じくトークンを求めます。設定の「アクセストークン」を入れてください。
  - `web-camera/vendor/` に置いたモデル (`prepare_web.py` の取得したもの・`--model` で置いたもの) は配りません。
- **サーバーなしで開くとき** (`web-camera/` を GitHub Pages や Cloudflare Pages などの静的ホスティングに置く場合):
  検出 API がないことを自動で判断して、ブラウザ内の検出になります。HTTPS が必要なのは同じです。
  公開前に `prepare_web.py` を実行して、`vendor/` も一緒に置いてください。
- **新しい版のモデルに、開き直さずに切り替わります。** 監視を始めるときと、監視中は 1 時間ごとに `vendor/model.json` を
  確かめ、版が変わっていたら、今の版で検出を続けながら新しい版を準備して、次の検出から使います
  (読み込めなければ今の版で続け、次に確かめるときにもう一度試します)。Service Worker のキャッシュには、
  最後に取得した 1 つの版だけを残します。
- 検出したら、そのスマホから音 (設定で選んだもの) とバイブで知らせます (1 回見つけたらすぐ。見えている間は鳴らし続け、
  見えなくなるか「音を止める」を押すと止まります)。
  **LINE / FCM への通知は送れません** (トークンをブラウザに置くと盗まれるため。通知が要るならサーバーモードを使う)。
- 計測値 (Mac の Chromium): WebAssembly 1 スレッド 約 200 ms / 枚、複数スレッド 約 60〜90 ms / 枚、WebGPU 約 20〜50 ms / 枚 (初回は約 0.9 秒)。
  複数スレッドで動くのは、COOP / COEP のヘッダーを付けて配信したとき (`crossOriginIsolated`) だけです。サーバー (`poopcam-server`) と
  Cloudflare の公開版 ([docs/deploy-cloudflare.md](docs/deploy-cloudflare.md)) は付けています。ヘッダーを付けられないホスティング
  (GitHub Pages など) では、1 スレッドで動きます。
  **古いスマホでの速さは未計測**です。遅いときは、設定の送信間隔を伸ばしてください。
- 検出結果は Python 版とほぼ同じです (同じ写真で検出の有無は一致、枠は数 px、確信度は 0.0〜0.07 の差)。
  画像の縮小方法がブラウザと OpenCV で少し違うためです。
- **高い所に置いたカメラなど、画面の中で小さなフン**を見つけるため、ブラウザ内検出は既定で **4x2 のタイルと画像全体**で
  検出します (設定の「詳しい設定」の「タイル分割」。サーバーの `DETECT_TILE_COLS=4` / `DETECT_TILE_ROWS=2` /
  `DETECT_TILE_FULL=true`、重なり 0.2 と同じ手順)。画像全体も見るので、近くで撮った大きなフンも見落としません。
  分けているときは、映像の上にタイルの境目 (点線) と「タイル 4x2 + 全体」を表示します。推論は 9 回になります
  (Mac の WebGPU で、1 枚約 0.2〜0.3 秒)。速さを優先するなら「なし」を選びます。検出する範囲 (`DETECT_ROI`) の
  切り出しは、サーバーだけです。
  - 高い所に置いた 4K のカメラ (Tapo) の映像は、`prepare_web.py` の既定のモデル (今は poop-overhead v1) で、4x2 にすると見つかります。
    分けないと見つかりません。1920 に縮めた録画や、スマホのアプリの画面写真も同じです。
    同梱の `poop.onnx` では、タイルに分けても見つかりませんでした。

### API

| メソッド | パス | 内容 |
|---|---|---|
| GET | `/` | PWA (`vendor/` の中は ONNX Runtime Web だけ) |
| GET | `/vendor/model.json` | ブラウザ内検出の設定。サーバーが今使っているモデルの名前・版・表示名・SHA-256・場所 (`url`。ファイルのパスは出さない) |
| GET | `/vendor/models/<名前>-v<版>.onnx` | サーバーが今使っているモデル (一覧ファイルの版のとき。トークンは要らない) |
| GET | `/api/model/local-<SHA-256 の先頭>.onnx` | サーバーが今使っているモデル (一覧ファイルにない手元のモデルのとき。トークンが要る) |
| GET | `/api/health` | 死活確認・検出対象クラス・使っているモデル (`model`: `source` が `release` なら一覧ファイルの版で、`name`・`version`・`label` が入る。`MODEL_PATH` のモデルは `local`。ファイルのパスは出さない) |
| POST | `/api/detect` | multipart の `image` (と `camera_id`) を受けて検出結果を返す |
| WS | `/ws/detect?camera_id=..` | 最初に `{"token": ".."}` を送り、`{"ready": true}` の後は JPEG をバイナリで送ると 1 枚ごとに JSON で結果を返す |
| GET | `/api/cameras` | サーバーにつないだカメラ (`RTSP_URL`) の一覧。なければ `{"cameras": []}` |
| GET | `/api/frame` | サーバーにつないだカメラの最新のコマ (JPEG)。ヘッダー `X-Frame-Seq` (番号)・`X-Frame-Age` (秒)。まだ届いていない・古すぎるときは 503 |

認証は HTTP が `Authorization: Bearer <token>`、WebSocket が接続直後の最初のメッセージ `{"token": "<token>"}` です
(トークンを URL に入れるとアクセスログに残るため)。画像は JPEG / PNG、5MB 以下・4096×4096 画素以下に限ります。
レスポンスの例:

```json
{"width": 960, "height": 540, "inference_ms": 52.1, "notified": ["dog"],
 "detections": [{"label": "dog", "confidence": 0.91, "box": [410, 220, 590, 470]}]}
```

## フン検出モデルを作る

[training/README.md](training/README.md) を参照してください (データ収集 → アノテーション → 学習 → ONNX 化)。

## 開発

```bash
pip install -e ".[dev]"     # server の依存も入る
pytest
ruff check .
node --test tests/web/*.test.mjs          # ブラウザ内検出の後処理・タイル分割、検出したときの音と鳴らし続ける判定 (Node 22 で確認)
```

PR ごとと `main` への push で、GitHub Actions (`.github/workflows/ci.yml`) が同じ 3 つを動かします (Python 3.11・Node 22)。
CI では、スキップしたテストがあると失敗にします。

## ディレクトリ構成

```
src/poopcam/         main.py (ラズパイのループ) / server.py (スマホ用 FastAPI) / pipeline.py (検出〜通知の共通処理)
                     camera.py / relay.py (カメラの映像を配る) / detector.py / storage.py / config.py / notify/
                     model_manifest.py (一覧ファイル) / model_update.py (最新のモデルに切り替える)
web-camera/          スマホ用 PWA (index.html / app.js / sw.js / manifest。設定・表示・計算は settings.js などに分けてある)
training/            学習・ONNX エクスポート
scripts/             ラズパイへのインストール・起動
systemd/             サービス定義
docs/                ハードウェア・ラズパイのセットアップ
```

## 今後

古いスマホのペットカメラに必要なものを足していきます (順番は #47 のコメント)。

- 外のスマホから、家のスマホの映像を見る (WebRTC、#59)
- 見つけたことを、外のスマホに Web Push で知らせる (#60)
- 外のスマホから、家のスマホに声を届ける (#61)
- 見つけた場面を残して、あとから見返す (#62)
- 古いスマホでの速さ・発熱・電池の計測 (#18)

ラズパイモード・家のサーバー・LINE / FCM には、新しい機能を足しません。IP カメラ (Tapo) は、別のリポジトリ
[hidezoh/poopcam-ipcam](https://github.com/hidezoh/poopcam-ipcam) で続けます。

## ライセンス

このリポジトリのコードは **GNU Affero General Public License v3.0 (AGPL-3.0)** で公開しています
(全文は [LICENSE](LICENSE))。モデルの学習・変換に使う ultralytics (YOLOv8) が AGPL-3.0 のため、
それに合わせています。

- **ネットワーク経由で使わせる場合も対象です。** 改変したサーバー (`poopcam-server`) を
  他の人に使わせるときは、その改変版のソースコードを利用者に提供してください。
  自分と家族だけで使う分には、特に何かする必要はありません。
- **他の人にネットワーク経由で使ってもらう場合**は、PWA の画面下にある「ソースコード」リンクが
  AGPL-3.0 第 13 条の「ソースの入手先の提示」になります。改変して公開するときは、
  `web-camera/index.html` のリンクを改変版のソースの場所 (自分のフォークなど) に変えてください。
  画面には学習データ (CC BY 4.0) のクレジットも表示しています。消さないでください。
- 学習済みモデル (`poop.onnx`) は、YOLOv8 (AGPL-3.0) と学習データ (CC BY 4.0) の両方の対象です。
  リポジトリに含めています (`src/poopcam/models/poop.onnx`、約 12MB)。
  再配布するときは [NOTICE.md](NOTICE.md) の表示を付けてください。
- 使っているライブラリのライセンスと、学習データのクレジットは [NOTICE.md](NOTICE.md) にまとめています。
