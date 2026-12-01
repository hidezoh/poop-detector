# 学習したモデルを公開する手順

自分で学習したモデル (`.onnx`) を、他の人が使えるように公開するときの手順と、モデルカードの雛形です。
**この手順は、公開の準備までです。実際に公開する (Release を作る) 前に、必ず自分で内容を確かめてください。**

## 公開してよいものと、いけないもの

| 公開してよい | 公開しない |
|---|---|
| 学習した ONNX ファイル (パスを消したもの) | 学習に使った映像・動画・タイル画像・ラベル |
| 評価の結果 (数字と、使った動画の数・日数) | `training/runs/` の中の画像 (`train_batch*.jpg`、`labels.jpg`、`val_batch*.jpg` には、学習画像が写っている) |
| 学習のコマンドと設定 | `.pt` (重みのチェックポイント。この手順書は ONNX だけを対象にする) |

家の中の映像から作ったデータは、公開リポジトリにも Release にも入れません。モデルだけを公開します。

**モデルの名前・タイトル・モデルカードの説明に、カメラのメーカー名・商品名を入れません。** 用途 (天井から見下ろすカメラ向け、など) で名付けます (例: `poop-overhead`)。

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

### 3. ハッシュを控える

```bash
shasum -a 256 dist/poop-overhead.onnx
```

### 4. モデルカードを書く

下の雛形を埋めて、`dist/poop-overhead.md` に保存します。**使い方 (タイル分割の設定) を必ず書いてください。**
タイルで学習したモデルは、画像全体を 1 回で検出する使い方では、働きません。

### 5. GitHub の Releases に置く

ファイルは約 12MB あります。Git のリポジトリに入れると、履歴が増え続けて、あとから消せません。Releases に置きます。

```bash
gh release create poop-overhead-v1 dist/poop-overhead.onnx \
    --title "poop-overhead v1 (天井から見下ろす 4K カメラ向け)" --notes-file dist/poop-overhead.md
```

**これが、実際の公開です。** 実行する前に、`dist/poop-overhead.onnx` と `dist/poop-overhead.md` の中身を、もう一度確かめてください。
公開したあとの削除や差し替えは、すでにダウンロードされたものには効きません。

### 6. 使う側の手順を、README に足す

```bash
curl -L -o src/poopcam/models/poop-overhead.onnx <Release のファイルの URL>
shasum -a 256 src/poopcam/models/poop-overhead.onnx    # モデルカードのハッシュと同じこと
```

## モデルカードの雛形

```markdown
# poop-overhead v1

天井から見下ろす 4K の魚眼カメラ (見守りカメラ) の映像で、犬のフンを検出するモデルです。YOLOv8n を、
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
