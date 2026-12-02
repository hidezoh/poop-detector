# 第三者のソフトウェア・データのライセンス

このリポジトリ自体は AGPL-3.0 ([LICENSE](LICENSE)) です。以下は、利用している部品のライセンスです。
いずれも AGPL-3.0 と組み合わせて使えるものです (確認日: 2026-11-30)。

## 学習データ (必ず表示が必要)

| 名前 | 提供元 | ライセンス |
|---|---|---|
| Dog Poop (version 2) | Roboflow Universe, workspace `cj-capstone`, project `dog-poop-13vwg` https://universe.roboflow.com/cj-capstone/dog-poop-13vwg | CC BY 4.0 https://creativecommons.org/licenses/by/4.0/ |

画像そのものはリポジトリに含めていません。学習した重み
(`src/poopcam/models/poop.onnx`、YOLOv8n を上のデータでファインチューニングしたもの) は
リポジトリに含めています。重みを再配布する場合は、この表示 (作者・出典・ライセンス) を付けてください。
重みには学習による改変が含まれます。再現手順は [training/README.md](training/README.md) にあります。

## 音声 (必ず表示が必要)

| ファイル | 作り方 | 条件 |
|---|---|---|
| `web-camera/sounds/zundamon-unchi.wav` (「うんち！」)、`web-camera/sounds/zundamon-unchi-nanoda.wav` (「うんちなのだ！」) | **VOICEVOX:ずんだもん** (VOICEVOX エンジン 0.26.2、ずんだもん ノーマル。[scripts/make_voice.py](scripts/make_voice.py)) | ずんだもんの音源利用規約 https://zunko.jp/con_ongen_kiyaku.html と VOICEVOX の利用規約 https://voicevox.hiroshiba.jp/term/ |

この 2 つの音声ファイルは AGPL-3.0 ではなく、上の規約に従います (確認日: 2026-12-02)。

- 使うときは、クレジット「VOICEVOX:ずんだもん」を、少し探せば分かる場所に表示してください (この PWA は画面の下に表示しています)。
- 公序良俗に反する利用・政治や宗教の活動・虚偽や誤解を招く内容などには使えません。そのほかの条件は、上の規約を確かめてください。
- この音声をほかの人に使わせるときは、その人にも上の規約を守ってもらってください (VOICEVOX の利用規約)。

## モデル

| 名前 | ライセンス | 用途 |
|---|---|---|
| YOLOv8 / ultralytics (Ultralytics) | AGPL-3.0 | 学習・ONNX 変換のベース。ラズパイでの推論には使わない |
| poop-overhead v1 (`poop-overhead.onnx`、[GitHub の Releases](https://github.com/hidezoh/poopcam/releases/tag/poop-overhead-v1)) | AGPL-3.0。学習データの一部は Dog Poop (CC BY 4.0) | `poop.onnx` を、Dog Poop と、作者が撮影した映像から作ったタイル (非公開) で追加学習したもの。高い所に置いた 4K のカメラ向け。公開版の PWA (ブラウザ内検出) の既定のモデル。再配布するときは、上の学習データの表示を付けてください |

## 開発用のスキル (Claude Code)

| 名前 | 出典 | ライセンス |
|---|---|---|
| refactor-plan (`.claude/skills/refactor-plan/`) | [github/awesome-copilot](https://github.com/github/awesome-copilot/tree/c0d4a0583c55c829aa0f20b98423cb2bc1242ae1/skills/refactor-plan) の `skills/refactor-plan/SKILL.md` (コミット c0d4a05、2026-05-11 の版) を、**そのまま**置いたもの | MIT (Copyright GitHub, Inc.。全文は `.claude/skills/refactor-plan/LICENSE`) |

アプリには含まれません (リポジトリを開いた Claude Code が読む、開発用の指示だけです)。更新するときは、上流の
最新の版を読み直してから、コミットの番号を変えてください。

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
