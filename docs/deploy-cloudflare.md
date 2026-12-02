# Cloudflare で公開する (ブラウザ内検出版)

サーバーなしで動く PWA (`web-camera/`) を、Cloudflare Workers の静的アセットとして公開する手順です。
2026-11-30 に、PR #2 の時点 (d824f49) の版を実際に公開して確かめ、同じ日に `main` の 3a7900d (`sw.js` は v9) で公開し直しました。

## 公開すると

- URL を知っている人は誰でも開けます。
- ブラウザ内検出は、映像が端末の外に出ません。LINE / FCM には通知しません (音とバイブだけ)。
- 検出サーバーがないので、PWA は `api/health` が 404 になることで「サーバーなし」と判断し、ブラウザの中で検出します。

## 前提

- Node.js (`npx`) と Cloudflare のアカウント。wrangler は **4.162.0** を使いました (公開から 2 週間以上たった版を選ぶ方針です)。
- `npx wrangler@4.162.0 login` でログイン済み。対話できない環境では、`CLOUDFLARE_API_TOKEN` を使います。
- 公開先のアカウントは `npx wrangler@4.162.0 whoami` で確かめます。

## 手順

リポジトリのルートで実行します。作業用のフォルダはリポジトリの外に作ります。

```bash
# 1. モデルと ONNX Runtime Web を用意する (web-camera/vendor/ ができる。Git 管理外)
#    モデルは、Releases の poop-overhead v1 (高い所に置いた 4K のカメラ向けに追加学習したもの) を、ハッシュを確かめて取得する
python scripts/prepare_web.py
shasum -a 256 web-camera/vendor/model.onnx   # 1dff294f35c97038045c41cd033d449bac20258c53ffbabbf7d9c5a1b80f18a5

# 2. 公開用のフォルダを作る。Git のコミットから取り出すので、作業ツリーの余計なファイルが入らない
WORK=$(mktemp -d)
mkdir "$WORK/site"
git archive HEAD web-camera | tar -x -C "$WORK/site" --strip-components=1
cp -R web-camera/vendor "$WORK/site/vendor"
```

`$WORK/site/_headers` を次の内容で作ります。

```
# COOP / COEP で crossOriginIsolated にすると、ONNX Runtime Web (WebAssembly) が複数スレッドで動く。
# このページは外部のリソースを読まない (ONNX Runtime Web とモデルは vendor/ に置いている) ので影響しない。
/*
  Cross-Origin-Opener-Policy: same-origin
  Cross-Origin-Embedder-Policy: require-corp
  X-Content-Type-Options: nosniff
  Referrer-Policy: no-referrer
```

`$WORK/wrangler.jsonc` を次の内容で作ります。

```jsonc
{
  "name": "poop-camera",
  "compatibility_date": "2026-11-13",
  "assets": {
    "directory": "./site",
    // 見つからないパスは 404 にする (api/health が 404 → PWA が「サーバーなし」と判断する)
    "not_found_handling": "none"
  },
  "workers_dev": true,
  "preview_urls": false
}
```

公開します。

```bash
cd "$WORK" && npx wrangler@4.162.0 deploy --message "poopcam $(git -C <リポジトリ> rev-parse --short HEAD)"
```

完了すると、`https://poop-camera.<アカウントのサブドメイン>.workers.dev` の形の URL が表示されます。

## 確かめること

```bash
URL=<表示された URL>
curl -sI "$URL/" | grep -i cross-origin          # COOP / COEP が付いている
curl -sI "$URL/vendor/ort/ort-wasm-simd-threaded.wasm" | grep -i content-type   # application/wasm
curl -s -o /dev/null -w "%{http_code}\n" "$URL/api/health"   # 404 (サーバーなしの判定に使う)
curl -s "$URL/vendor/model.json"                  # {"names":["Home","Poop"],"target_classes":["Poop"]}
curl -s "$URL/vendor/model.onnx" | shasum -a 256  # 公開したモデル (poop-overhead v1) のハッシュと同じ
```

ブラウザで開き、「サーバーなし: このブラウザの中で検出します」と出ること、「画像・動画を選んで検出」でフンの写真に枠が付くことを確かめます。
2026-11-30 の公開では、検証データのフンの写真 1 枚で `Poop 89%` を検出しました (Python 版は 0.887)。

## なぜ Pages ではなく Workers か

wrangler 4.162.0 の `pages project create` は、Workers に統合された新しい Pages に回され、静的ファイルの場所を見つけられずに止まりました (何も作られていません)。wrangler は、従来の Pages に直接作るなら `--force` を付けるよう案内しています。この経路は試していません。

## 更新するとき

PWA の静的ファイルを変えたら、`web-camera/sw.js` の `VERSION` を上げます (`CLAUDE.md` の決まりです)。そのあと、同じ手順で公開すると、新しい版に差し替わります。

## 公開をやめるとき

```bash
npx wrangler@4.162.0 delete poop-camera
```
