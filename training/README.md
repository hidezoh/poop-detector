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
