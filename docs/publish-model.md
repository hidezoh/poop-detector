# 学習したモデルを公開する手順

自分で学習したモデル (`.onnx`) を、他の人が使えるように公開するときの手順と、モデルカードの雛形です。
**この手順は、公開の準備までです。実際に公開する (Release を作る) 前に、必ず自分で内容を確かめてください。**

公開したモデルのうち、どの版を「最新」として配るかは、リポジトリの一覧ファイル [`models/latest.json`](../models/latest.json)
で決めます (下の「一覧ファイル」)。**Release を作っただけでは、まだ配られません。** 試したあとに、一覧ファイルを PR で更新します。

## 公開してよいものと、いけないもの

| 公開してよい | 公開しない |
|---|---|
| 学習した ONNX ファイル (パスを消したもの) | 学習に使った映像・動画・タイル画像・ラベル |
| 評価の結果 (数字と、使った動画の数・日数) | `training/runs/` の中の画像 (`train_batch*.jpg`、`labels.jpg`、`val_batch*.jpg` には、学習画像が写っている) |
| 学習のコマンドと設定 | `.pt` (重みのチェックポイント。この手順書は ONNX だけを対象にする) |

家の中の映像から作ったデータは、公開リポジトリにも Release にも入れません。モデルだけを公開します。

**モデルの名前・タイトル・モデルカードの説明に、カメラのメーカー名・商品名を入れません。** 用途 (高い所に置いたカメラ向け、など) で名付けます (例: `poop-overhead`)。

## ライセンスの確認

- ベースの YOLOv8 (ultralytics) は **AGPL-3.0**、元の学習データ (Dog Poop) は **CC BY 4.0** です。
  学習したモデルは、この 2 つの対象になります (`NOTICE.md` と [training/README.md](../training/README.md) に出典を書いてあります)。
- 公開するモデルは **AGPL-3.0 で配布し、出典を表示**します。リポジトリがすでに AGPL-3.0 なので、同じ形で足ります。
- 追加の学習データを**自分で撮った映像から作った**ときは、出典の欄に「作者が撮影した映像から作成 (非公開)」と書きます。
- 学習データを公開しない場合に、AGPL の「ソース」に学習データが含まれるかは、はっきりしていません。
  商用や製品にするときは、ultralytics のライセンスを確認してください。

## 手順

### 1. 評価を確かめる

学習に使っていない動画で、見逃しと誤検出を測り、結果を控えます。
学習の途中に出る検証の成績は、学習と同じ動画のコマ (同じフン) を含むと、高く出すぎます。
**学習にも検証にも使っていない動画での結果**を書いてください。

### 2. メタデータのパスを消す

ONNX には、学習したときのファイルの場所 (`/Users/<ユーザー名>/...`) が入ります。

```bash
python training/strip_onnx_metadata.py src/poopcam/models/poop-overhead.onnx -o dist/poop-overhead.onnx
```

- 絶対パスを、ファイル名だけにします。クラス名 (`names`)、ライセンス、URL は残ります。
- メタデータ以外の場所にパスが残っているときは、書き出さずに終了コード 1 で終わります。
- モデルの出力は変わりません (確かめ済み: 同じ入力で完全に一致)。

確認します (何も表示されなければ、パスは残っていません)。

```bash
grep -a -c "/Users/\|/home/" dist/poop-overhead.onnx    # 0 になること
```

### 3. ハッシュと大きさを控える

```bash
shasum -a 256 dist/poop-overhead.onnx
wc -c < dist/poop-overhead.onnx    # バイト数 (一覧ファイルの size)
```

### 4. モデルカードを書く

下の雛形を埋めて、`dist/poop-overhead.md` に保存します。**使い方 (タイル分割の設定) を必ず書いてください。**
タイルで学習したモデルは、画像全体を 1 回で検出する使い方では、働きません。

### 5. GitHub の Releases に置く

ファイルは約 12MB あります。Git のリポジトリに入れると、履歴が増え続けて、あとから消せません。Releases に置きます。
タグは `<name>-v<version>`、ファイル名は `<name>.onnx` にします (一覧ファイルのテストが、この形を確かめます)。

```bash
gh release create poop-overhead-v1 dist/poop-overhead.onnx \
    --title "poop-overhead v1 (高い所に置いた 4K のカメラ向け)" --notes-file dist/poop-overhead.md
```

**これが、実際の公開です。** 実行する前に、`dist/poop-overhead.onnx` と `dist/poop-overhead.md` の中身を、もう一度確かめてください。
公開したあとの削除や差し替えは、すでにダウンロードされたものには効きません。

### 6. 試す

Release に置いたファイルを、配る前に試します。手元の一覧ファイルの写しを新しい版に書き換え、`--manifest` で渡します
(`url` は、このリポジトリの Releases しか指せません)。

```bash
cp models/latest.json dist/next.json    # name・version・label・url・sha256・size・names などを新しい版に書き換える
python scripts/prepare_web.py --manifest dist/next.json   # Release から取得し、SHA-256・大きさ・クラス名を確かめる
WORK=$(mktemp -d) && deploy/cloudflare/build-site.sh "$WORK"   # 公開用のフォルダ (今のコミットの web-camera/ + vendor/)
(cd "$WORK" && npx wrangler@4.162.0 dev)   # 公開版と同じ配り方。PWA で、フンの写真・録画に枠が付くこと
```

`poopcam-server` は、`web-camera/vendor/` のモデルではなく、サーバーが使っているモデルを PWA に配ります。
サーバーで試すときは、同じファイルを `MODEL_PATH` に置き、`MODEL_UPDATE=off` にして確かめます
(README の「1. モデルを用意する」。`auto` のままだと、今の一覧ファイルの版に切り替わります)。一覧ファイルにまだない版は
「手元のモデル」として扱うので、PWA の「このスマホ」で試すときは、`SERVER_API_TOKEN` を設定し、PWA の設定に
アクセストークンを入れます。

### 7. 一覧ファイルを PR で更新する (配り始める)

`models/latest.json` を新しい版に書き換えて、PR を出します。PR がマージされて `main` に入った時点で、「最新」が変わります
(サーバー版が一覧ファイルを取りに行く URL は `https://raw.githubusercontent.com/hidezoh/poopcam/main/models/latest.json` 。
数分キャッシュされるので、少し遅れて配られます)。同じ PR で、README の「1. モデルを用意する」の例も新しい版にします。

- `MODEL_UPDATE=auto` のサーバー版 (`poopcam-server` と `poopcam`) は、次に確かめたとき (既定は 1 日 1 回と起動時) に、
  新しい版を取得して、再起動せずに切り替えます。`TARGET_CLASSES` のクラスが `names` にない版には切り替えないので、
  クラス名を変えるときは、README と `.env.example` の勧める `TARGET_CLASSES` も同じ PR で直します。

- `pytest` が、一覧ファイルの書式 (必須の項目、`sha256` が 64 桁の 16 進、`url` がこのリポジトリの Releases か) を確かめます。
- 前の版に戻すときも、一覧ファイルを前の版に戻す PR を出します。

## 一覧ファイル (`models/latest.json`)

「最新のモデル」を決めるファイルです。`scripts/prepare_web.py` (公開版の PWA の `vendor/`)・サーバー版のモデルの更新
(`poopcam.model_update`。README の「モデルの自動更新」)・公開版の自動公開 (`scripts/check_pwa.py`) が読みます
(読む処理は `poopcam.model_manifest`)。ブラウザ版は、これから作った `vendor/model.json` を読んで、新しい版に切り替えます。

```json
{
  "schema": 1,
  "name": "poop-overhead",
  "version": 1,
  "label": "高い所に置いたカメラ向け",
  "url": "https://github.com/hidezoh/poopcam/releases/download/poop-overhead-v1/poop-overhead.onnx",
  "sha256": "1dff294f35c97038045c41cd033d449bac20258c53ffbabbf7d9c5a1b80f18a5",
  "size": 12774171,
  "names": ["Home", "Poop"],
  "target_classes": ["Poop"],
  "recommended": { "tiles": "4x2" }
}
```

| 項目 | 内容 |
|---|---|
| `schema` | 書式の版 (今は 1)。読む側は、知らない版の一覧ファイルでは切り替えず、今のモデルを使い続ける。読み方が変わるときだけ上げる (項目を足すだけなら上げない。読む側は、知らない項目を無視する) |
| `name` | モデルの名前。英小文字・数字・ハイフンだけ (ファイル名にも使うため)。カメラのメーカー名・商品名を入れない |
| `version` | 版 (1 からの整数) |
| `label` | 画面に出す日本語の表示名。用途で表し、カメラのメーカー名・商品名を入れない |
| `url` | このリポジトリの Releases のファイル (`https://github.com/hidezoh/poopcam/releases/download/` の下の `.onnx`)。ほかの場所を指していたら、読む側で断る |
| `sha256` | SHA-256 (64 桁の 16 進、小文字)。取得したら必ず確かめる |
| `size` | バイト数。上限は 100MB (ラズパイの SD カードと通信量のため) |
| `names` | クラス名 (クラスの番号の順)。ONNX を開かなくても (`onnxruntime` がなくても) クラス名が分かる。`prepare_web.py` は、`onnxruntime` があれば ONNX のメタデータと同じかも確かめる |
| `target_classes` | 知らせる対象にするクラス (`names` の中から) |
| `recommended` | 勧める使い方 (任意)。`tiles` はタイルの分け方 (`4x2` の形か `none`)。カメラによって変わるので、使う側の設定は上書きせず、表示やログに出すだけにする |

- 一覧ファイルに書くのは、Releases に公開したモデルだけです。家の映像から作った非公開のモデルは書きません。

### `vendor/model.json` (ブラウザ内検出が読む)

`scripts/prepare_web.py` が、一覧ファイルから書き出します。ブラウザは ONNX のメタデータを読めず、版も見分けられないためです。
ブラウザは、監視を始めるときと 1 時間ごとにこのファイルを取り直し、版 (`sha256`・`url`・`target_classes`) が変わっていたら、
新しいモデルに切り替えます (#40)。`poopcam-server` が配る PWA では、サーバーが今使っているモデルから、サーバーが同じ形で
作ります (`recommended` はありません。手元のモデルの `url` は `../api/model/local-<SHA-256 の先頭 16 桁>.onnx` で、トークンが要ります)。

| 項目 | 一覧ファイルの版 | `--model` で手元のモデルを使ったとき |
|---|---|---|
| `names`・`target_classes` | クラス名と、知らせる対象 | ONNX から読んだクラス名と、`--target` (既定は `Poop`) |
| `source` | `"release"` | `"local"` |
| `name`・`version`・`label` | 一覧ファイルの値 | `null` (画面では「手元で用意した AI」のように出す。ファイル名・パスは書かない) |
| `sha256` | 一覧ファイルの値 | 置いたファイルから計算した値 |
| `recommended` | 一覧ファイルの値 (なければ `{}`) | `null` |
| `url` | モデルの場所 (`model.json` の場所からの相対)。`models/<name>-v<version>.onnx` | `models/local-<SHA-256 の先頭 16 桁>.onnx` |

- モデルの URL は版ごとに変えます。`model.json` は新しいのにモデルは古い (キャッシュに残っていた) という組み合わせを起こさないためです。
  ブラウザは、取得したモデルの SHA-256 が `sha256` と同じかも確かめます (確かめられるのは HTTPS か localhost で開いたときだけ)。
- `prepare_web.py` は、前の版のモデル (と、以前の置き場所 `vendor/model.onnx`) を消します。
- 手元のモデル (`--model`) は、手元で静的に配って試すためのものです。公開用のフォルダ (`deploy/cloudflare/build-site.sh`) には
  入れられません (`source` が `release` でなければ止まります)。

## モデルカードの雛形

```markdown
# poop-overhead v1

高い所に置いた 4K の魚眼カメラ (見守りカメラ) の映像で、犬のフンを検出するモデルです。YOLOv8n を、
[Dog Poop](https://universe.roboflow.com/cj-capstone/dog-poop-13vwg) と、作者が撮影した映像から作ったタイルで追加学習しました。

- クラス: `Home` (0)、`Poop` (1)。通知の対象は `Poop` だけにしてください (大文字・小文字を区別)
- ライセンス: AGPL-3.0 (YOLOv8)。学習データの一部は CC BY 4.0 (Dog Poop, cj-capstone)
- SHA-256: `<shasum の結果>`

## 使い方 (必ずタイルに分けて検出します)

画像全体を 1 回で検出する使い方では、見つかりません。

    MODEL_PATH=src/poopcam/models/poop-overhead.onnx
    TARGET_CLASSES=["Poop"]
    CONFIDENCE_THRESHOLD=0.5
    DETECT_TILE_COLS=3
    DETECT_TILE_ROWS=2

4K の映像を 3x2 のタイルに分けて検出します (推論は 1 コマあたり 6 回)。

## 学習データ

- 元: Dog Poop (Roboflow Universe, CC BY 4.0) `<枚数>` 枚
- 追加: 作者が撮影した映像 `<本数>` 本 (`<日数>` 日分、フン `<個数>` 個) から作ったタイル `<枚数>` 枚 (非公開)

## 評価 (学習にも検証にも使っていない動画)

| 動画 | フン | 見つけたコマ | 誤検出 |
|---|---|---|---|
| `<日付>` | `<個数>` | `<n>/<N>` | `<n>` |

## 限界

- 学習に使ったフンの数は `<個数>` 個だけで、見た目の違うフンに通用するかは分かりません。
- 同じ部屋・同じカメラでの結果です。ほかの場所では、未確認です。
- 誤検出の割合は、フンのない映像で `<測った / 測っていない>`。
```
