# Cloudflare で公開する (ブラウザ内検出版)

サーバーなしで動く PWA (`web-camera/`) を、Cloudflare Workers の静的アセットとして公開する手順です。
2026-11-30 に、PR #2 の時点 (d824f49) の版を実際に公開して確かめ、同じ日に `main` の 3a7900d (`sw.js` は v9) で公開し直しました。

**ふだんは GitHub Actions が公開し直します** (下の「自動の公開」、#41)。`main` で、公開するもの (`web-camera/`・一覧ファイル
`models/latest.json`・`deploy/cloudflare/` など) が変わると、公開版が新しい版に替わります。手作業の手順 (下の「手順」) は、
ワークフローと同じスクリプトを使います。

## 公開すると

- URL を知っている人は誰でも開けます。
- ブラウザ内検出は、映像が端末の外に出ません。LINE / FCM には通知しません (音とバイブだけ)。
- 検出サーバーがないので、PWA は `api/health` が 404 になることで「サーバーなし」と判断し、ブラウザの中で検出します。

## 使うファイル

| ファイル | 中身 |
|---|---|
| `deploy/cloudflare/_headers` | すべてのパスに付けるヘッダー (COOP / COEP・`nosniff`・`no-referrer`)。サーバーの `PWA_HEADERS` とそろえる (テストで確かめる) |
| `deploy/cloudflare/wrangler.jsonc` | Worker の名前 (`poop-camera`)・静的アセットの場所 (`./site`)・見つからないパスを 404 にする設定 |
| `deploy/cloudflare/build-site.sh` | 公開用のフォルダを作る (`<作業フォルダ>/site` と `<作業フォルダ>/wrangler.jsonc`) |
| `scripts/check_pwa.py` | 公開用のフォルダ、または公開版が、一覧ファイルの版になっているかを確かめる (下の「確かめること」) |
| `.github/workflows/deploy-pwa.yml` | 自動の公開。共通の手順は `.github/actions/pwa-site` |

## 前提

- Python (`requests` が入っていれば動きます。`onnxruntime` は要りません)、Node.js (`npx`) と Cloudflare のアカウント。
- wrangler は **4.162.0** を使います (公開から 2 週間以上たった版を選ぶ方針です)。
- 手作業で公開するときは、`npx wrangler@4.162.0 login` でログイン済み。対話できない環境では、`CLOUDFLARE_API_TOKEN` を使います。
  公開先のアカウントは `npx wrangler@4.162.0 whoami` で確かめます。

## 手順

リポジトリのルートで実行します。作業用のフォルダはリポジトリの外に作ります。ワークフロー (`deploy-pwa.yml`) と同じ手順です。

```bash
# 1. モデルと ONNX Runtime Web を用意する (web-camera/vendor/ ができる。Git 管理外)
#    モデルは、一覧ファイル models/latest.json の版 (今は poop-overhead v1。高い所に置いた 4K のカメラ向けに
#    追加学習したもの) を、Releases からハッシュを確かめて取得する
python scripts/prepare_web.py

# 2. 公開用のフォルダを作る。web-camera/ は Git のコミット (HEAD) から取り出すので、作業ツリーの余計なファイルが入らない。
#    $WORK/site に web-camera/・vendor/・_headers を、$WORK に wrangler.jsonc を置く。モデルは vendor/model.json の
#    url が指す 1 つの版 (vendor/models/<名前>-v<版>.onnx) だけを入れる。手元のモデル (prepare_web.py --model) なら止まる
WORK=$(mktemp -d)
deploy/cloudflare/build-site.sh "$WORK"

# 3. 公開用のフォルダが、一覧ファイルの版になっているかを確かめる
python scripts/check_pwa.py --dir "$WORK/site"

# 4. 公開する
REV=$(git rev-parse --short HEAD)
(cd "$WORK" && npx wrangler@4.162.0 deploy --message "poopcam $REV")
```

完了すると、`https://poop-camera.<アカウントのサブドメイン>.workers.dev` の形の URL が表示されます。
この URL はアカウントに紐づくので、リポジトリ・Issue・PR には書きません。

公開せずに設定を確かめるだけなら、4. で `--dry-run` を付けます (ログインも要りません)。

## 確かめること

```bash
PWA_URL=<表示された URL> python scripts/check_pwa.py
```

次のことを確かめます。公開の直後は前の版が返ることがあるので、合わなければ 10 秒あけて 6 回まで確かめ直します。
URL は表示しません (引数ではなく環境変数で渡すのも、そのためです)。

- `vendor/model.json` の名前・版・SHA-256 が、一覧ファイル (`models/latest.json`) と同じで、`url` がその版のモデル
  (`models/<名前>-v<版>.onnx`) を指す
- そのモデル (`vendor/models/<名前>-v<版>.onnx`) の SHA-256 が、一覧ファイルと同じ
- `sw.js` が、手元の `web-camera/sw.js` と同じ (静的ファイルが新しい版に替わっている)
- ONNX Runtime Web の wasm の `Content-Type` が `application/wasm`
- `/` に `_headers` のヘッダー (COOP / COEP など) が付いている
- `api/health` が 404 (PWA が「サーバーなし」と判断する)

ブラウザで開き、「停止中。開始すると、このスマホの中で見張ります (LINE には送りません)」と出ること、「画像・動画を選んで検出」でフンの写真に枠が付くことを確かめます。
2026-11-30 の公開では、検証データのフンの写真 1 枚で `Poop 89%` を検出しました (Python 版は 0.887)。

## 自動の公開 (GitHub Actions)

`.github/workflows/deploy-pwa.yml` が、上の手順をそのまま動かします。

| きっかけ | すること |
|---|---|
| PR (公開するものを変えたとき) | 公開用のフォルダを作って確かめ、`wrangler deploy --dry-run` を通す。**secret は使わない** (fork からの PR にも渡さない) |
| `main` への push (公開するものが変わったとき)・手動の実行 (`workflow_dispatch`、`main`) | 同じ確認のあと公開し、公開版を確かめる (上の「確かめること」) |

- 「公開するもの」は、`models/latest.json`・`web-camera/`・`deploy/cloudflare/`・`scripts/prepare_web.py`・`scripts/check_pwa.py`・
  `src/poopcam/model_manifest.py`・`.github/actions/`・このワークフローです。新しいモデルを配るときは、一覧ファイルを変える PR を
  `main` にマージすると、公開版も新しいモデルに替わります。開いたままのスマホも、次に確かめたとき (監視を始めるときと
  1 時間ごと) に新しい版に切り替わります (#40。モデルの URL は版ごとに変わるので、古い `model.json` と新しいモデルが
  組み合わさることはありません)。
- **Cloudflare の secret がまだないときは、公開を飛ばします** (ワークフローは失敗にせず、ログと実行の要約に「公開を飛ばしました」と出します)。
  公開版は前の版のまま動きます。片方の secret だけがあるときは、置き忘れなので失敗にします。
- 公開に失敗しても、前の版がそのまま動きます (Workers は、アップロードが成功した版にだけ切り替わります)。失敗は、ワークフローの
  失敗として GitHub が知らせます。
- **公開リポジトリなので、Actions のログは誰でも読めます。** アカウントのサブドメインを含む URL は、ログに出しません。
  `wrangler deploy` の表示は、`*.workers.dev` とメールアドレスの形の文字列を伏せてから出します。公開を確かめる URL は、表示ではなく
  wrangler の出力ファイル (`WRANGLER_OUTPUT_FILE_PATH`) から読み、念のため `::add-mask::` で伏せます。
- `main` への push が続いたときは、順に動きます (待っている実行は、いちばん新しいものだけが残ります)。

### secret の置き方 (はじめに 1 回)

1. Cloudflare で API トークンを作ります。権限は **Account / Workers Scripts / Edit だけ**にし、対象のアカウントを公開に使う
   アカウントだけにします (アカウント全体の権限にはしません)。
2. GitHub のリポジトリの Settings → Environments で、environment **`cloudflare`** を作ります (ワークフローが一度動くと、
   保護なしで自動で作られます)。Deployment branches and tags を「Selected branches and tags」にして、`main` だけを足します
   (`main` 以外から secret を使えないようにする)。
3. その environment の secret に、`CLOUDFLARE_API_TOKEN` (1. のトークン) と `CLOUDFLARE_ACCOUNT_ID` (アカウント ID) を置きます。
4. Actions の「公開版の PWA」を、`main` で手動で実行 (`workflow_dispatch`) します。「公開する」のジョブが通ること、ログに
   アカウントのサブドメインやメールアドレスが出ていないこと (`<伏せた>.workers.dev` や `***` になっていること) を確かめます。
   トークンの権限が足りないと、`wrangler deploy` が認証のエラーで止まります (前の版は動いたまま)。

## なぜ Pages ではなく Workers か

wrangler 4.162.0 の `pages project create` は、Workers に統合された新しい Pages に回され、静的ファイルの場所を見つけられずに止まりました (何も作られていません)。wrangler は、従来の Pages に直接作るなら `--force` を付けるよう案内しています。この経路は試していません。

## 更新するとき

PWA の静的ファイルを変えたら、`web-camera/sw.js` の `VERSION` を上げます (`AGENTS.md` の決まりです)。`main` にマージすると、
自動の公開が新しい版に差し替えます。手作業なら、同じ手順で公開します。

## 公開をやめるとき

```bash
npx wrangler@4.162.0 delete poop-camera
```

自動の公開も止めるときは、environment の secret を消すか、ワークフローを無効にします (secret がなければ、公開を飛ばします)。
