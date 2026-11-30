# 第三者のソフトウェア・データのライセンス

このリポジトリ自体は AGPL-3.0 ([LICENSE](LICENSE)) です。以下は、利用している部品のライセンスです。
いずれも AGPL-3.0 と組み合わせて使えるものです (確認日: 2026-11-30)。

## 学習データ (必ず表示が必要)

| 名前 | 提供元 | ライセンス |
|---|---|---|
| Dog Poop (version 2) | Roboflow Universe, workspace `cj-capstone`, project `dog-poop-13vwg` https://universe.roboflow.com/cj-capstone/dog-poop-13vwg | CC BY 4.0 https://creativecommons.org/licenses/by/4.0/ |

画像そのものはリポジトリに含めていません。学習した重み
(`src/poop_detector/models/poop.onnx`、YOLOv8n を上のデータでファインチューニングしたもの) は
リポジトリに含めています。重みを再配布する場合は、この表示 (作者・出典・ライセンス) を付けてください。
重みには学習による改変が含まれます。再現手順は [training/README.md](training/README.md) にあります。

## モデル

| 名前 | ライセンス | 用途 |
|---|---|---|
| YOLOv8 / ultralytics (Ultralytics) | AGPL-3.0 | 学習・ONNX 変換のベース。ラズパイでの推論には使わない |

## ライブラリ

| 名前 | ライセンス |
|---|---|
| ONNX Runtime | MIT |
| ONNX Runtime Web (ブラウザ内検出。`scripts/prepare_web.py` が取得して配信元に置く) | MIT |
| OpenCV (opencv-python-headless) | Apache-2.0 |
| NumPy | BSD-3-Clause ほか |
| Pydantic / pydantic-settings | MIT |
| Requests | Apache-2.0 |
| google-auth | Apache-2.0 |
| FastAPI | MIT |
| Uvicorn | BSD-3-Clause |
| python-multipart | Apache-2.0 |
| ONNX | Apache-2.0 |
| onnxslim | MIT |
| open_clip_torch | MIT |
| boto3 (任意) | Apache-2.0 |

## 画像・素材

`web-camera/icons/` のアイコンはこのリポジトリのために作ったものです (AGPL-3.0)。
