# モデル学習手順

## 学習データのクレジット

- データセット: **Dog Poop** (Roboflow Universe, workspace `cj-capstone`, project `dog-poop-13vwg`, version 2)
  - https://universe.roboflow.com/cj-capstone/dog-poop-13vwg
  - ライセンス: **CC BY 4.0**（再配布・改変・商用利用が可能。作者名とライセンスの表示が必要）
  - 画像はリポジトリに含めていません (`training/dataset/` は `.gitignore` 済み)。
- 学習した重み (`poop.onnx`) も、この CC BY 4.0 の表示と、ベースの YOLOv8 の AGPL-3.0 の両方の対象です。

## 学習結果 (2026-11-29)

上記のデータセットで、YOLOv8n を Apple M3 の CPU で 50 エポック (約 2 時間) 学習しました。

```bash
python training/train.py --data "training/dataset/Dog Poop.v2i.yolov8/data.yaml" \
    --epochs 50 --device cpu
python training/export_onnx.py --weights training/runs/poop/weights/best.pt --output poop.onnx
```

| 検証データ (184 枚、元写真単位で分割) | mAP50 | mAP50-95 |
|---|---|---|
| 全体 | 0.995 | 0.861 |
| Poop | 0.990 | 0.821 |
| Home | 1.000 | 0.901 |

検証データは学習データと同じ部屋・同じ撮影条件なので、**実際の使用時はこれより低くなります**。
学習に使っていない Wikimedia Commons の犬のフンの写真 (屋外・路上が中心) 8 枚では 5 枚で検出でき、
フンのないバスの写真での誤検出はありませんでした。室内で使うなら、設置場所で撮った写真で
必ず確認し、足りなければその写真を足して再学習してください。

使い方 (`.env`)。`Home` は通知の対象にしません。

```dotenv
MODEL_PATH=src/poopcam/models/poop.onnx
TARGET_CLASSES=["Poop"]
```

## 学習データの扱い (元写真単位の分割)

Roboflow の拡張コピー (`xxx.rf.<hash>.jpg`) は、同じ元写真から作られた別画像です。
学習と検証に画像単位でランダムに分けると、同じ写真が両方に入って精度が過大に出るため、
`train.py` は**元写真の名前ごとにまとめて**検証用 (15%) に分けます。検証用データがないデータセットでも動きます。

COCO には「犬のフン」のクラスがないため、初期状態では `dog` クラスで代用しています。
本番運用では、自分で集めた画像で YOLOv8n をファインチューニングして `poop` クラスを検出させます。

学習は **GPU のある PC か Google Colab** で行い、ラズパイには ONNX ファイルだけを持っていきます。

## 1. 環境

```bash
pip install -e ".[training]"
```

> ultralytics は AGPL-3.0 です。学習・エクスポートにだけ使い、ラズパイ側の推論は
> ONNX Runtime で行う構成にしています。成果物を配布する場合はライセンスを確認してください。

## 2. データセットを集める

- 実際に設置するカメラの画角・高さ・時間帯 (朝/昼/夕方/夜間 IR) で撮るのが一番効きます。
- 目安: 最初は 200〜500 枚、精度を見ながら追加。フンが**写っていない**画像 (芝生・落ち葉・石・
  おもちゃ) も 1〜2 割入れると誤検出が減ります。
- 公開データセット (Roboflow Universe の dog poop 系など) を足してもよいが、ライセンスを確認する。

## 3. アノテーション

[Label Studio](https://labelstud.io/) や [CVAT](https://www.cvat.ai/) で矩形を付け、YOLO 形式で書き出します。

```
training/dataset/
├── data.yaml
├── images/
│   ├── train/  *.jpg
│   └── val/    *.jpg
└── labels/
    ├── train/  *.txt   # 1 行 1 物体: <class_id> <cx> <cy> <w> <h> (0〜1 に正規化)
    └── val/    *.txt
```

`data.yaml` の例:

```yaml
path: training/dataset
train: images/train
val: images/val
names:
  0: poop
```

画像・ラベルは `.gitignore` 済みです (`data.yaml` だけコミットできます)。

`train` / `val` には、フォルダのほかに画像の一覧ファイル (`train: train.txt`) や、それらのリスト
(`train: [images/a, images/b]`) も書けます (ultralytics と同じ)。`val` を書かないときは、`train` の
フォルダから元写真単位で検証用 (15%) を切り出します (`train` がフォルダのときだけ)。

## 動画から追加学習する (固定カメラ・高解像度)

4K などの映像の中の小さなフンは、画像全体を 640px に縮めると、見つかりません。推論と同じタイル
(`DETECT_TILE_COLS` / `DETECT_TILE_ROWS`) に切り出した画像で追加学習すると、見つけられるようになります。
カメラもフンも動かないので、枠を付ける作業は、動画ごとに 1 回で済みます (`training/video_tiles.py`)。
動画や、そこから作った画像・ラベルは、家の中が写るので公開しません (`training/dataset/` は Git の管理外)。

1. 動画を `training/dataset/` の中に置きます。
2. フンの候補を探します。動画の中央値の画像 (動く犬が消えて、動かないものが残る) と、候補の一覧ができます。
   ```bash
   python training/video_tiles.py candidates 動画.mp4 --out 出力先
   ```
3. `training/video_tiles.example.yaml` をコピーして、動画ごとのフンの枠 (動画の原寸の座標) と、
   `train` / `val` / `test` の分け方を書きます。
4. 見えているかの判定を、画像で確かめます (緑 = 使う、赤 = 犬が重なっている・まだない = 使わない)。
   ```bash
   python training/video_tiles.py check 設定.yaml --out 出力先
   ```
5. タイルの画像とラベル (YOLO 形式) と `data.yaml` を書き出します。
   ```bash
   python training/video_tiles.py build 設定.yaml --out training/dataset/overhead-tiles
   ```
6. 元のデータと混ぜて、学習済みの重みから追加学習します。`data.yaml` には、元のデータの分割
   (`training/runs/poop/split/` に、`train.py` が作ります) と、タイルのフォルダを、**絶対パス**で並べて書きます。
   ```yaml
   train: [/絶対パス/training/runs/poop/split/train/images, /絶対パス/training/dataset/overhead-tiles/train/images]
   val: [/絶対パス/training/runs/poop/split/val/images, /絶対パス/training/dataset/overhead-tiles/val/images]
   names: {0: Home, 1: Poop}
   ```
   ```bash
   python training/train.py --data training/dataset/overhead-tiles/data.yaml \
       --model training/runs/poop/weights/best.pt --epochs 30 --device mps --name poop-overhead
   python training/export_onnx.py --weights training/runs/poop-overhead/weights/best.pt --output poop-overhead.onnx
   ```
7. **学習に使っていない動画**で、見逃しと誤検出を数えます。
   ```bash
   python training/video_tiles.py evaluate 設定.yaml --layouts 1x1 3x2 \
       --models 今=src/poopcam/models/poop.onnx 追加学習=src/poopcam/models/poop-overhead.onnx
   ```

注意:

- **同じフンが写る動画は、必ず同じ `split` にします。** 別に分けると、同じフンで学習と検証をして、
  成績が高く出すぎます。本当に未知のフンで測れるのは、別の日の `test` の動画だけです。
- フンの例 (動かないフン 1 か所が 1 例) が少ないと、その見た目に偏ります。別の日・別の見た目のフンを足してください。
- フンのない映像 (1 日分など) で誤検出を測るまでは、見逃しの数だけで、モデルを信用しないでください。
- 使うときは、学習と同じタイルに分けて検出します (`DETECT_TILE_COLS` / `DETECT_TILE_ROWS`)。
  画像全体を 1 回で検出する使い方には、合いません。

### 結果 (2026-12-01、高い所に置いた Tapo の 4K のカメラ)

元の Dog Poop と、Tapo の動画 3 本 (2 日分。枠を付けたフンは 3 か所) から作ったタイル (学習用 966 枚、検証用 763 枚) を
混ぜて、`training/runs/poop/weights/best.pt` から Mac の GPU (`--device mps`) で 30 エポック (約 55 分) 学習しました。
できたモデルは、パスを消して、GitHub の [Releases (poop-overhead-v1)](https://github.com/hidezoh/poopcam/releases/tag/poop-overhead-v1) に
公開しました (2026-12-02。モデルカードも同じページ)。リポジトリには入れていません。家の映像・タイル画像は公開していません。

学習にも検証にも使っていない**別の日の動画** (別の形のフン 1 か所、0.5 秒おきの 48 コマ) での結果 (確信度 0.5 以上):

| モデル | 画像全体 | 3x2 のタイル |
|---|---|---|
| 同梱の `poop.onnx` | 見つけた 0/48、誤検出 0 | 見つけた 0/48、誤検出 3 (0.25 以上は 16) |
| 追加学習 | 見つけた 0/48、誤検出 0 | **見つけた 48/48、誤検出 0** (0.25 以上は 1) |

- 本当に未知のフンは 1 か所だけで、48 コマは同じフンを見ています。フンのない長い映像での誤検出の割合は、まだ測っていません。
- 学習中の mAP50 (0.999) は、検証用の動画のフンが学習用の動画と同じフンだったので、高く出すぎています。
- 一般の写真 (元の Dog Poop の検証用 184 枚、フン 153 個、タイルなし) では、同梱の `poop.onnx` と同じく 152 個を見つけ、
  誤検出は 4 (同梱は 2) でした。
- 使い方: `MODEL_PATH=src/poopcam/models/poop-overhead.onnx`、`TARGET_CLASSES=["Poop"]`、`CONFIDENCE_THRESHOLD=0.5`、
  `DETECT_TILE_COLS=3` (4 でも可)、`DETECT_TILE_ROWS=2` (`DETECT_ROI` は設定しない)。

## 4. 学習

```bash
python training/train.py --data training/dataset/data.yaml --epochs 100 --imgsz 640
```

結果は `training/runs/poop/weights/best.pt`。`mAP50` が 0.8 前後を目安に、足りなければ画像を足します。

## 5. ONNX にエクスポートしてラズパイへ

```bash
python training/export_onnx.py --weights training/runs/poop/weights/best.pt --output poop.onnx
scp src/poopcam/models/poop.onnx pi@raspberrypi.local:~/poopcam/src/poopcam/models/
```

ラズパイの `.env` を変更してサービスを再起動します。`TARGET_CLASSES` は `data.yaml` の `names` と
同じ綴りにします (大文字・小文字も区別。上の例の `data.yaml` なら `poop`、Roboflow の Dog Poop なら `Poop`)。

```dotenv
MODEL_PATH=src/poopcam/models/poop.onnx
TARGET_CLASSES=["poop"]
```

```bash
sudo systemctl restart poopcam
```

## 6. 学習したモデルを公開するとき

ONNX には、学習したときのファイルの場所 (`/Users/<ユーザー名>/...`) が入ります。公開する前に消します。

```bash
python training/strip_onnx_metadata.py src/poopcam/models/poop.onnx -o dist/poop.onnx
```

リポジトリに入っている `src/poopcam/models/poop.onnx` を差し替えるときも、`--in-place` で消してからコミットします
(`tests/test_strip_onnx_metadata.py` が、同梱のモデルにパスがないことを確かめます)。

家の中の映像から作った学習データや、`training/runs/` の中の画像は、公開しません。
手順 (Release に置く、モデルカードの雛形、ライセンス) は [docs/publish-model.md](../docs/publish-model.md) です。

## 参考: YOLO-World (学習なし) は犬のフンには使えなかった

YOLO-World は、検出したいものを文字で指定できるモデルです。`export_onnx.py --classes` で
クラスを固定した ONNX を作れば、そのまま `detector.py` で動きます。

```bash
pip install -e ".[world]"
python training/export_onnx.py --weights yolov8s-worldv2.pt \
    --classes "dog poop" "dog" "person" --output world.onnx
```

ただし、Wikimedia Commons の犬のフンの写真 8 枚 (2026-11-27) で試したところ、
"dog poop" / "dog feces" / "pile of dog poop" など 7 通りの言い方のどれでも、確信度は最大 0.1 にとどまりました。
同じモデルでも、バスの写真では person 0.92 / bus 0.89 と正しく検出できています。
汎用の学習データにフンがほとんど含まれていないためと考えられ、**フン検出には上記のファインチューニングが必要**です。

## 速度を上げたいとき

- `--imgsz 320` でエクスポート (と学習) し、`.env` の `INPUT_SIZE=320` にする。小さい物体は苦手になる。
- `DETECTION_INTERVAL_SEC` を伸ばす (フンは動かないので 2〜5 秒間隔でも十分)。
- Raspberry Pi AI Kit / AI HAT+ (Hailo) を使う場合は Hailo 向けに別途コンパイルが必要 (未対応)。
