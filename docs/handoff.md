# 引き継ぎメモ (2026-11-30)

2026-11-30 までの作業のうち、コードや Git の履歴からは分からないことをまとめたものです。
状態は変わるので、古くなったら更新するか、消してください。

## 今の状態 (2026-11-30 時点)

- リポジトリは [hidezoh/poopcam](https://github.com/hidezoh/poopcam) です。旧名は poop-detector で、同じ日に改名しました (旧 URL は GitHub が転送します)。
- マージ済み: #1 (スマホモード・学習済みモデル・AGPL-3.0)、#2 (ブラウザ内検出)、#3 (`data.yaml` の一覧ファイル対応)、#4 (poopcam に改名)、#5 と #6 (停止したあとに届いた推論・送信の結果を捨てる修正を `main` に入れる)。
- **#5 は、ベースが `main` ではなく `chore/rename-poopcam` でした。** #4 が `main` にマージされた 14 秒後に、そのブランチへマージされたため、修正が `main` に入らず、#6 (`chore/rename-poopcam` → `main`) で反映しました。積んだ PR は、前の PR をマージした直後にベースを `main` に替えてください。
- Codex のレビューは、PR に `@codex review` とコメントすると頼めます。数分で、指摘 (インラインコメント) か「問題なし」が付きます。これまでは、指摘 → 修正 → 直した内容を説明するコメントと `@codex review`、の順で進めました。

## 決めたことと理由

1. **名前は poopcam** にした。[ysakae/poop-detector](https://github.com/ysakae/poop-detector) が同じ名前で同じ用途 (犬のトイレの検知と通知) で、検索で紛れるため。候補は poopcam / unchi-cam / scoopalert / poop-sentry / doodycam で、GitHub と PyPI で同名がないことを確かめた。poopwatch は RTSP カメラで検知する別のツールと、scoop-alert は同名の別用途のリポジトリと重なるので避けた。
2. PWA の `localStorage` のキー (`poop-camera-settings`) は、保存済みの設定 (トークン) が消えないように、改名後も変えていない。
3. **ブラウザ内検出では LINE / FCM に通知しない。** トークンをブラウザに置くと盗まれるため。通知はその端末の音とバイブだけで、LINE / FCM が要るときはサーバーで検出する。
4. 同梱モデル `poop.onnx` のクラス名は `Home` と `Poop` で、**大文字・小文字を区別する** (`TARGET_CLASSES=["Poop"]`)。`.env.example` と `config.py` の既定は、`yolov8n.onnx` と `["dog"]` のまま。同梱モデルを既定にするかは決めていない。
5. ONNX Runtime Web は 1.22.0 のハッシュを固定し、実行時に外部の CDN を読まない (`scripts/prepare_web.py`)。
6. 公開するときは COOP / COEP のヘッダーを付ける。`crossOriginIsolated` になり、WebAssembly が複数スレッドで動く (推論が約 226 ms から約 88 ms に速くなった)。FastAPI のサーバーから配信する PWA には、まだ付いていない。
7. **積んだ PR は、マージの順番を間違えやすい。** 次からは `main` に対して PR を作る。積むなら、前の PR をマージした直後に、ベースを `main` に替える。

## 計測したことと、未確認のこと

| 項目 | 結果 |
|---|---|
| ブラウザ内検出の推論 (Mac の Chromium、入力 640) | WebAssembly 1 スレッドで約 226 ms、複数スレッド (COOP / COEP あり) で約 88 ms、WebGPU で約 44 ms (初回は約 0.9 秒) |
| 同梱モデルの精度 (検証データ 184 枚。学習と同じ部屋) | mAP50 0.995 (Poop は 0.990) |
| 学習に使っていない屋外・路上の写真 | 8 枚中 5 枚で検出。フンのないバスの写真での誤検出はなかった |
| Python 版とブラウザ版の結果 | 同じ写真で検出の有無は一致。枠は数 px、確信度は 0.0〜0.07 の差 |
| **未測定** | 古いスマホでの速さ・発熱・電池。本物のスマホのカメラでの動作 (確認は、映像を差し替えた Playwright で行った) |

## 公開しているもの

Cloudflare Workers の静的アセット `poop-camera` に、PR #2 の時点 (d824f49) のブラウザ内検出版を公開しています。**改名前の版**なので、画面のソースコードのリンクは旧 URL です (転送されるので動きます)。`main` の最新 (`sw.js` は v9) で、公開し直してください。手順とやめ方は [deploy-cloudflare.md](deploy-cloudflare.md) です。

公開 URL にはアカウントのサブドメインが入るため、このメモには書いていません。Cloudflare の Workers 一覧で `poop-camera` を探してください。

## 次にやること (優先順)

1. #7 (この文書とスクリプト) をマージする。そのあと、マージ済みのリモートブランチ (`feat/phone-camera`、`feat/browser-inference`、`fix/train-data-lists`、`fix/stale-results`、`chore/rename-poopcam`、`docs/handoff`) を消す。
2. 公開中の Worker を、最新の `main` で公開し直す。
3. 古いスマホで速さを測る。公開した URL を開き、「画像を選んで検出」か「監視を開始」を試すと、画面に推論の時間 (ms) が出る。
4. (提案・未承認) 端末に応じた検出場所の切り替え。下の節を参照。
5. CI (GitHub Actions で `pytest`、`ruff check .`、`node --test tests/web/detector.test.mjs`) は、まだない。
6. 同梱モデルを既定にするかを決める。
7. 屋外の精度を上げる。[ScatSpotter](https://arxiv.org/abs/2412.16473) (屋外の犬のフンの画像 9,000 枚以上、CC BY 4.0) を追加で学習する案がある。使うときは `NOTICE.md` にクレジットを足す。競合の調査は [competitors.md](competitors.md) です。

## 提案: 端末に応じて検出場所を切り替える (未承認・未着手)

「性能が足りない端末だけサーバーで検出する」という案です。**検出はできる端末ならブラウザで行い、通知は必ずサーバーから送る**形を提案しました。

| 端末 | 検出する場所 | サーバーに送るもの |
|---|---|---|
| 性能が足りる | ブラウザ | 連続で見つけたときの 1 枚だけ。サーバーが自分のモデルで確かめてから LINE / FCM に送る |
| 性能が足りない | サーバー | 毎回の画像 (今のサーバーモードのまま) |
| サーバーがない | ブラウザ | なし (今と同じく、音とバイブだけ) |

- **足りるかの判定**: ①WebAssembly の SIMD に対応しない端末 (iOS 16.4 未満、Chrome 91 未満など) は、45MB を取る前に `WebAssembly.validate` で見分けてサーバーへ回す。②開始時に数回推論し、中央値が送信間隔の半分を超えたらサーバーへ回す。③推論が続けて失敗したらサーバーへ回す。設定には「自動 / サーバー / ブラウザ」を残し、手動でも固定できるようにする。端末の性能値 (`navigator.deviceMemory` など) は Safari で取れないので、実際に動かして測る。
- **連続検出の数え方**: 今のサーバーは、カメラごとに「3 回続けて見つけたら通知」と数えている。見つけたときだけ送ると、サーバーには「途切れた」ことが分からない。連続の判定はブラウザで行い、確定した 1 枚だけを送る形に変える。サーバー側にも、その 1 枚を確かめて通知する受け口が要る (`/api/` 以下なので、`RequestGuard` でトークンが要る)。
- **サーバーから配信する PWA**: COOP / COEP を付けないと、ブラウザ内検出が 1 スレッドになる。
- **利点**: 3 秒ごとに長辺 960px の JPEG を送ると、1 枚を 100KB と仮定して 1 台で 1 日に約 2.9GB。ブラウザで検出すれば、見つけたときの数枚だけになる。普段の映像が Cloudflare Tunnel を通らなくなり、サーバーの負荷も下がる。
- **注意**: 発熱と電池 (ブラウザからは温度を測れないので、送信間隔を伸ばして負荷を下げる)。しきい値は古いスマホで測ってから決める。

## ラズパイですでに動かしている場合の移行

改名で、サービス名とパスが変わりました。`git pull` のあとに次を行います。

1. `sudo systemctl disable --now poop-detector && sudo rm /etc/systemd/system/poop-detector.service`
2. `.env` の `MODEL_PATH` を `src/poopcam/models/...` に直す
3. `./scripts/install_on_pi.sh` をもう一度実行する (`poopcam.service` が入る)

## ローカルのディレクトリ名を変える

`scripts/rename_project_dir.sh` が、手順をまとめて行います。**Claude のセッションと、このプロジェクトの Orca のターミナル、dev サーバを閉じてから、Orca の外のターミナルで実行してください。**

```bash
cd ~
~/development/poop-detector/scripts/rename_project_dir.sh --dry-run   # まず、やることと確認の結果だけを見る
~/development/poop-detector/scripts/rename_project_dir.sh             # 実行 (確認を聞く)
```

- **Orca の手順**: Orca の CLI には、プロジェクトの削除コマンドがない (`orca repo` は `list / add / show / set / hide / unhide`)。そのため、旧プロジェクトを `orca repo hide` で隠し、名前を変えたあとに `orca repo add --path` で登録し直す。`orca worktree rm` は、チェックアウトをディスクから消すおそれがあるので使わない。
- **ディレクトリ名を変えると壊れるもの**: `.venv` (中の `poopcam` コマンドの shebang と、editable install の `.pth` に絶対パスが入っている)。Claude の履歴 (`~/.claude/projects/` と、Orca のプロファイルの `projects/` に、パスをキーにして置かれている)。スクリプトは `.venv` を作り直し、履歴を新しいキーへ移す。リポジトリのファイルには、旧パスを書いた箇所はない。
- **`.venv` の追加の依存 (extras)**: 作り直す前の `.venv` に何が入っているかを調べて、同じものを入れ直す (`dev` は常に入れる)。`.[dev]` だけを入れ直すと、`training` (ultralytics・onnx) や `world` (open-clip-torch) や `s3` (boto3) が消えるため。この環境では `dev,server,training,world` が検出される。`training` の入れ直しは、`uv` のキャッシュがなければ torch などのダウンロードが入るので時間がかかる。調べられないとき、または変えたいときは `--extras dev,training,s3` のように指定する (`--extras none` で何も入れない)。
- **リンクした git worktree**: 旧ディレクトリの中にある worktree は、新しいパスを `git worktree repair` に渡さないと直らない (引数なしだと、成功を返すのに壊れたまま)。スクリプトは新しいパスを求めて渡し、直したあとに開けるかを確かめる。この環境には、リンクした worktree はない。
- **引き継がれないもの**: Orca の作業カード (状態・コメント・リンクした PR)。Claude に出した許可 (`~/.claude.json` の `projects`)。
- 途中で止まったら、原因を直して同じコマンドをもう一度実行すると、続きから進む。やめて元に戻す手順は、止まったときに表示される。
- 改名が済んだら、スクリプトは消してよい。

## 作業の進め方と環境 (AI エージェント向け)

- コメント・ドキュメント・コミットメッセージ・PR は日本語。コミットは `種別: 要約` の形式で、目的ごとに分ける。`main` へ直接 push しない。
- 修正は、まず**直す前のコードで不具合を再現**してから直し、直したあとと比べて確かめてきた。ブラウザの確認は Playwright で、カメラは canvas の映像で代用し、ONNX Runtime の推論を遅らせて、停止や再開が重なる場面を作った。
- このマシンのサンドボックスでは、次のことが起きる。
  - `git push`、`gh`、`orca`、`wrangler` は、サンドボックスの外で実行しないと、証明書の検証や接続に失敗する。
  - `.git/config` に書き込めないので、`git switch -c` は `--no-track` を付ける。
  - `~/.npm` に書き込めないので、`npm_config_cache` を一時フォルダにする。
  - Playwright の `browser_run_code_unsafe` が読めるスクリプトは、プロジェクトの中だけ (`.playwright-mcp/` に置き、使い終わったら消す)。
  - 前のコマンドで起動したプロセスは、サンドボックスの中からは止められない。
- このリポジトリは公開されている。メールアドレス、アカウントに紐づく URL、ローカルの絶対パスは、ドキュメントにもコミットメッセージにも書かない。
