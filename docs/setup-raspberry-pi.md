# ラズパイのセットアップ手順

Raspberry Pi 5 + Raspberry Pi OS (Bookworm, 64bit) を前提にしています。

## 1. OS を書き込む

1. PC に [Raspberry Pi Imager](https://www.raspberrypi.com/software/) を入れる。
2. デバイス: Raspberry Pi 5 / OS: **Raspberry Pi OS Lite (64-bit)** (画面不要なので Lite で十分)。
3. 「設定を編集する」で以下を設定:
   - ホスト名: `raspberrypi` (任意)
   - ユーザー名・パスワード
   - Wi-Fi (SSID / パスワード / 国: JP)
   - タイムゾーン: Asia/Tokyo
   - サービス: **SSH を有効化** (公開鍵認証を推奨)
4. microSD に書き込み、ラズパイに挿して起動。

## 2. SSH で接続して更新

```bash
ssh pi@raspberrypi.local
sudo apt update && sudo apt full-upgrade -y
sudo reboot
```

## 3. カメラの接続確認

電源を切った状態でカメラケーブルを挿す (Pi 5 は CAM/DISP 0 か 1)。

```bash
# カメラモジュール
rpicam-hello --list-cameras
rpicam-still -o test.jpg        # 撮影して scp で PC に持ってきて確認

# USB カメラ
ls /dev/video*
```

認識しない場合は、ケーブルの向き (端子面) と `/boot/firmware/config.txt` の
`camera_auto_detect=1` を確認する。

## 4. アプリをインストール

```bash
sudo apt install -y git
git clone git@github.com:hidezoh/poopcam.git ~/poopcam
cd ~/poopcam
./scripts/install_on_pi.sh
```

private リポジトリなので、ラズパイ上で `ssh-keygen` した公開鍵を GitHub の Deploy key
(読み取り専用) に登録しておく。

スクリプトが行うこと:

- apt で `python3-picamera2` などを入れる
- `--system-site-packages` 付きの venv を作り、本パッケージを入れる
- `.env` をテンプレートから作る (権限 600)
- systemd サービスを登録・有効化する (まだ起動はしない)

## 5. モデルを配置

テンプレートの `.env` のままなら、この手順は要りません。同梱のフン検出モデル (`poop.onnx`、clone で入っている) で動き出し、
起動したあと、一覧ファイルの最新のモデルを取得して、再起動せずに切り替えます (`MODEL_UPDATE=auto`。README の「モデルの自動更新」)。
取得したモデルは `src/poopcam/models/` に、今の版と 1 つ前の版だけを置きます (1 つ約 13MB)。

COCO の `dog` で代用するときだけ、PC で `python training/export_onnx.py` を実行し、できた ONNX をコピーして、
`.env` を `MODEL_PATH=src/poopcam/models/yolov8n.onnx`・`TARGET_CLASSES=["dog"]`・`MODEL_UPDATE=off` にします:

```bash
scp src/poopcam/models/yolov8n.onnx pi@raspberrypi.local:~/poopcam/src/poopcam/models/
```

## 6. 設定

```bash
nano ~/poopcam/.env
```

- カメラモジュールなら `CAMERA_BACKEND=picamera2`
- LINE / FCM の認証情報 (README の「通知先を設定」)
- FCM のサービスアカウント JSON は `~/poopcam/secrets/` に置く

```bash
scp firebase-service-account.json pi@raspberrypi.local:~/poopcam/secrets/
```

## 7. 動作確認

```bash
cd ~/poopcam
./scripts/run_detector.sh --dry-run          # Ctrl+C で止める
# フンの写真で通知まで確認 (dog で代用する設定なら、犬の写真)
./scripts/run_detector.sh --image poop.jpg --once
```

## 8. 常駐させる

```bash
sudo systemctl start poopcam
systemctl status poopcam
journalctl -u poopcam -f
```

再起動後も自動で起動します。設定を変えたら `sudo systemctl restart poopcam` 。

## トラブルシューティング

| 症状 | 確認すること |
|---|---|
| `picamera2` が import できない | venv を `--system-site-packages` で作ったか。`sudo apt install python3-picamera2` |
| カメラを開けない | 他のプロセス (rpicam-hello など) が使っていないか。ユーザーが `video` グループにいるか |
| 推論が遅い・本体が熱い | Active Cooler。`vcgencmd measure_temp` / `vcgencmd get_throttled` で確認。`INPUT_SIZE=320` |
| LINE に届かない | トークン、公式アカウントの友だち追加、月間送信数の上限 |
| FCM に届かない | サービスアカウントの権限、デバイストークンの期限切れ (アプリ再インストールで変わる) |
| SD カードが一杯 | `STORAGE_MAX_FILES` を下げる。`journalctl --vacuum-size=100M` |
