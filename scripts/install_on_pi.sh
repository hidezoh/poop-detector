#!/usr/bin/env bash
# ラズパイ (Raspberry Pi OS Bookworm 64bit) へのインストールスクリプト。
# リポジトリを clone したディレクトリで実行する:
#   cd ~/poop-detector && ./scripts/install_on_pi.sh
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_USER="$(id -un)"
SERVICE_NAME="poop-detector"

echo "==> インストール先: ${APP_DIR} (ユーザー: ${APP_USER})"

echo "==> apt パッケージ"
sudo apt-get update
# picamera2 は pip では入れにくいので apt で入れる
sudo apt-get install -y python3-venv python3-pip python3-picamera2 libcamera-apps \
  libgl1 libglib2.0-0

echo "==> Python 仮想環境 (picamera2 を使うため --system-site-packages)"
if [[ ! -d "${APP_DIR}/.venv" ]]; then
  python3 -m venv --system-site-packages "${APP_DIR}/.venv"
fi
"${APP_DIR}/.venv/bin/pip" install --upgrade pip
"${APP_DIR}/.venv/bin/pip" install -e "${APP_DIR}"
# S3 を使う場合: "${APP_DIR}/.venv/bin/pip" install -e "${APP_DIR}[s3]"

echo "==> .env"
if [[ ! -f "${APP_DIR}/.env" ]]; then
  cp "${APP_DIR}/.env.example" "${APP_DIR}/.env"
  chmod 600 "${APP_DIR}/.env"
  echo "   .env を作成しました。トークン等を設定してください: ${APP_DIR}/.env"
fi
mkdir -p "${APP_DIR}/secrets" && chmod 700 "${APP_DIR}/secrets"

echo "==> モデル確認"
if ! ls "${APP_DIR}"/src/poop_detector/models/*.onnx >/dev/null 2>&1; then
  echo "   [注意] ONNX モデルがありません。PC で training/export_onnx.py を実行し、"
  echo "          src/poop_detector/models/ にコピーしてください。"
fi

echo "==> systemd サービス登録"
sed -e "s|__APP_DIR__|${APP_DIR}|g" -e "s|__APP_USER__|${APP_USER}|g" \
  "${APP_DIR}/systemd/${SERVICE_NAME}.service" \
  | sudo tee "/etc/systemd/system/${SERVICE_NAME}.service" >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable "${SERVICE_NAME}"

cat <<EOF

完了しました。.env とモデルを用意したら起動してください:
  sudo systemctl start ${SERVICE_NAME}
  journalctl -u ${SERVICE_NAME} -f
EOF
