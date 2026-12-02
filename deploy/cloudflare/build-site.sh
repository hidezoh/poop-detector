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

if [ ! -f "$vendor/model.json" ] || [ ! -f "$vendor/model.onnx" ] || [ ! -d "$vendor/ort" ]; then
  echo "vendor/ がありません ($vendor)。先に python scripts/prepare_web.py を実行してください" >&2
  exit 1
fi
mkdir -p "$work"
if [ -n "$(ls -A "$work")" ]; then
  echo "作業フォルダが空ではありません ($work)。空のフォルダを指定してください" >&2
  exit 1
fi

mkdir "$work/site"
git -C "$repo" archive HEAD web-camera | tar -x -C "$work/site" --strip-components=1
# 取得の途中のファイル (model.onnx.new・*.part) は入れない
mkdir "$work/site/vendor"
cp -R "$vendor/ort" "$vendor/model.json" "$vendor/model.onnx" "$work/site/vendor/"
cp "$here/_headers" "$work/site/_headers"
cp "$here/wrangler.jsonc" "$work/wrangler.jsonc"

echo "公開用のフォルダを作りました: $(git -C "$repo" rev-parse --short HEAD) の web-camera/ + vendor/ + _headers"
