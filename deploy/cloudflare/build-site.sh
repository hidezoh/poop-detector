#!/usr/bin/env bash
# 公開版の PWA の、公開用のフォルダを作る (docs/deploy-cloudflare.md)。
#
#   deploy/cloudflare/build-site.sh <作業フォルダ> [vendor のフォルダ]
#
# <作業フォルダ>/site に PWA (web-camera/ の HEAD のコミット) と vendor/ と _headers を置き、
# <作業フォルダ>/wrangler.jsonc を置く。そのあと <作業フォルダ> で `npx wrangler@4.162.0 deploy` を実行する。
# 手作業の公開と GitHub Actions (.github/workflows/deploy-pwa.yml) の両方がこのスクリプトを使う。
#
# - web-camera/ は Git のコミットから取り出す (作業ツリーの、コミットしていない変更や余計なファイルを入れない)。
# - vendor/ (ONNX Runtime Web とモデル。Git 管理外) は、先に `python scripts/prepare_web.py` で作っておく。
#   モデルは vendor/model.json の url が指す 1 つ (vendor/models/<名前>-v<版>.onnx) だけを入れる。
#   一覧ファイルの版 (source が release) でなければ止める (手元のモデル (prepare_web.py --model) は、
#   家の映像から作ったものがあるので、公開しない)。
# - <作業フォルダ> は空か、まだないフォルダにする (前の公開の残りを混ぜない)。リポジトリの外に作る。
set -euo pipefail

if [ $# -lt 1 ] || [ $# -gt 2 ]; then
  echo "使い方: $0 <作業フォルダ> [vendor のフォルダ]" >&2
  exit 2
fi

here=$(cd "$(dirname "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
work=$1
vendor=${2:-$repo/web-camera/vendor}

if [ ! -f "$vendor/model.json" ] || [ ! -d "$vendor/ort" ]; then
  echo "vendor/ がありません ($vendor)。先に python scripts/prepare_web.py を実行してください" >&2
  exit 1
fi
# model.json が指すモデル (vendor/ からの相対)。形が違えば、ほかの場所を指しうるので止める
if ! model=$(python3 - "$vendor/model.json" <<'PY'
import json, re, sys
info = json.load(open(sys.argv[1], encoding="utf-8"))
if not isinstance(info, dict) or info.get("source") != "release":
    sys.exit("vendor/model.json が一覧ファイルの版ではありません (手元のモデルは公開しません。"
             "python scripts/prepare_web.py で一覧ファイルの版を置いてください)")
url = info.get("url")
if not isinstance(url, str) or not re.fullmatch(r"models/[a-z0-9]+(?:-[a-z0-9]+)*-v[1-9][0-9]*\.onnx", url):
    sys.exit(f"vendor/model.json の url が models/<名前>-v<版>.onnx ではありません: {url!r} "
             "(python scripts/prepare_web.py で作り直してください)")
print(url)
PY
); then
  exit 1
fi
if [ ! -f "$vendor/$model" ]; then
  echo "vendor/$model がありません ($vendor)。先に python scripts/prepare_web.py を実行してください" >&2
  exit 1
fi
mkdir -p "$work"
if [ -n "$(ls -A "$work")" ]; then
  echo "作業フォルダが空ではありません ($work)。空のフォルダを指定してください" >&2
  exit 1
fi

mkdir "$work/site"
git -C "$repo" archive HEAD web-camera | tar -x -C "$work/site" --strip-components=1
# モデルは model.json が指すものだけ (前の版・取得の途中のファイル (*.new・*.part) は入れない)
mkdir -p "$work/site/vendor/models"
cp -R "$vendor/ort" "$vendor/model.json" "$work/site/vendor/"
cp "$vendor/$model" "$work/site/vendor/$model"
cp "$here/_headers" "$work/site/_headers"
cp "$here/wrangler.jsonc" "$work/wrangler.jsonc"

echo "公開用のフォルダを作りました: $(git -C "$repo" rev-parse --short HEAD) の web-camera/ + vendor/ + _headers"
