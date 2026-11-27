#!/usr/bin/env bash
# 検出デーモンの起動スクリプト。systemd から呼ばれる。手動実行も可:
#   ./scripts/run_detector.sh --dry-run
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "${APP_DIR}"  # .env と相対パス (MODEL_PATH, STORAGE_DIR) の基準

if [[ ! -x .venv/bin/python ]]; then
  echo "仮想環境がありません。scripts/install_on_pi.sh を先に実行してください" >&2
  exit 1
fi

exec .venv/bin/python -m poop_detector.main "$@"
