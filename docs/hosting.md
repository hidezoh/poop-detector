# 検出サーバーを置く場所 (クラウドの候補、2026-12-02)

スマホモードの検出サーバー (`poopcam-server`) を、家の PC やラズパイではなくクラウドに置けるかを調べました。
料金と制限は、各公式ページを 2026-12-02 に読んだものです。変わるので、使う前に確かめてください。

## 結論

- **RTSP の IP カメラ (高い所に置いた Tapo など) は、家の中で検出します (ラズパイ・Mac)。** RTSP は家のネットワークの中でしか
  読めず、クラウドからは届きません。カメラをインターネットに出すのは危ないので、しません。
  ただし、家のサーバーがその映像をブラウザに配るとき (`/api/frame`) は、Cloudflare Tunnel を通して開くと、
  コマが家の外 (Cloudflare) を往復します ([decisions.md](decisions.md) の 25)。
- **古いスマホをカメラにして、家にサーバーを置かない**なら、クラウドに置けます。重さは小さい (下の計測) ので、
  小さな VM で足ります。
  - 安定して安いのは、**AWS Lightsail の $7 (1GB)** か **Fly.io の shared-cpu-1x (512MB)**。月 $5〜7 前後です。
  - Cloudflare にまとめるなら **Cloudflare Containers** (月 $13〜17 の見積もり。Workers の有料プランが要る)。
  - Oracle Cloud の無料枠は、負荷が小さいと「使っていない」と見なされて回収されるおそれがあり、常時の監視には向きません。
- **映像を端末の外に出したくない**なら、サーバーを置かず、公開版の PWA (ブラウザ内検出) を使います。
  この場合、LINE / FCM には通知できません ([decisions.md](decisions.md) の 3)。

## 検出サーバーの重さ (計測)

Mac (Apple M3、8 コア) で、`poopcam-server --dry-run` に同じ画像を続けて送り、プロセスの CPU 時間とメモリを測りました。
モデルは poop-overhead v1、確信度 0.5 です。

| 使い方 | 送る画像 | タイル | CPU 時間 / コマ | 推論 / コマ | メモリ (RSS) |
|---|---|---|---|---|---|
| 古いスマホをカメラに | 960x540 | なし | 0.16 秒 | 33 ms | 186 MB |
| 高い所に置いた 4K のカメラ | 3840x2160 | 4x2 | 1.12 秒 | 267 ms | 255 MB |

- CPU 時間は、複数のコアで並べて計算した合計です。クラウドの 1 vCPU は M3 のコアより遅いことが多いので、
  実際の CPU 時間は、ここから増えるかもしれません。置く先の VM で測り直してください。
- 3 秒ごとに 1 コマなら、スマホをカメラにした使い方は **1 vCPU の約 5%**、高い所に置いた 4K のカメラの使い方は **約 37%** です。
- メモリは 512 MB あれば足ります (1 GB あれば余裕があります)。

## 候補

| 候補 | 形 | 月額の目安 | 続けて使える CPU | 向き・注意 |
|---|---|---|---|---|
| 家のラズパイ / Mac (今の形) | 自分の機械 | 電気代だけ | 制限なし | RTSP のカメラはこれしかない。サーバーで検出する間は、RTSP の映像は家の外に出ない。ブラウザに映像を配る (`/api/frame`) ときと、スマホから送るときは、Cloudflare Tunnel を通すと家の外を往復する |
| AWS Lightsail | VM | $7 (1 GB、IPv4 付き) | 10% / vCPU (2 vCPU) | 料金が固定。IPv6 だけのプラン ($5、1 GB) は、IPv4 しかないサービス (GitHub など) に届かないことがあるので、IPv4 付きが無難 |
| Fly.io | VM | 256 MB は $2.19 (米国)。512 MB〜1 GB は数ドル (下の注) | shared は 6.25% (バーストあり) | 個人の Free プランは毎月 $5 分が付く。受信のデータは無料。3 秒ごとだと、続けて使える CPU の上限に近い (5 秒ごとなら余裕) |
| Cloudflare Containers | コンテナ (Worker から呼ぶ) | $13〜17 (下の計算) | インスタンスの大きさによる | Workers の有料プラン ($5/月) が要る。PWA の配信と同じ所に置ける。起動の時間と WebSocket の通り方は未確認 |
| Oracle Cloud Always Free | VM (ARM) | $0 (2 OCPU・12 GB まで) | 制限なし | 7 日間、CPU・ネットワーク・メモリの使用率がどれも 20% 未満だと回収されることがある。この用途は 20% を下回る。空きがなくて作れないこともある |
| Google Cloud Run | コンテナ (使わない間は止まる) | 未確認 (料金のページが読めなかった) | — | 1 日の一部だけ監視するなら向く。WebSocket の接続中の課金が分からないので、PWA の送信方法は HTTP にする |
| Cloudflare Workers の中で推論 | JavaScript | — | — | メモリが 128 MB まで、画像のデコードも自分で用意する必要がある。作るのが大変なので見送り |
| Cloudflare Workers AI | AI の実行環境 | — | — | 用意されたモデルしか使えない。自分のモデルの持ち込みは準備中 (Cog のコンテナ) で、ONNX には未対応 |

注:

- Fly.io は、2026-10-01 からの新しい料金のページ (shared-cpu-1x・256 MB が $2.19、shared-cpu-2x・512 MB が $4.39、
  shared-cpu-4x・1 GB が $8.78) と、料金の説明のページ (shared-cpu-1x の 512 MB が $3.69、1 GB が $6.70) で数字が
  合っていません。東京 (nrt) の料金も確かめられませんでした。料金の計算ツールで確かめてください。
- Lightsail の $5 のプランは、IPv4 付きは 512 MB、IPv6 だけは 1 GB です。
- 国内の VPS (さくら・ConoHa など) は、まだ調べていません。

## Cloudflare Containers の費用の計算

スマホをカメラにした使い方で、3 秒ごとに 1 コマ、30 日 (86 万 4,000 コマ) 動かし続けたときの見積もりです。

- インスタンスは basic (1/4 vCPU・1 GiB・4 GB)。lite (1/16 vCPU) は、1 コマに数秒かかるので向きません。
- 1 コマの CPU 時間は、上の計測から 0.1〜0.3 vCPU 秒とみました。

| 項目 | 単価 (有料プランの無料分を超えた分) | 1 か月 |
|---|---|---|
| メモリ (1 GiB を 30 日) | $0.0000025 / GiB 秒 (無料分 25 GiB 時間) | 約 $6.3 |
| ディスク (4 GB を 30 日) | $0.00000007 / GB 秒 (無料分 200 GB 時間) | 約 $0.7 |
| CPU (使った分だけ) | $0.000020 / vCPU 秒 (無料分 375 vCPU 分) | 約 $1.3〜4.7 |
| Workers の有料プラン | | $5 |
| 合計 | | **約 $13〜17** |

- メモリとディスクは、動いている間ずっと課金されます。3 秒ごとに送り続けると止まらないので、30 日分になります。
- 高い所に置いた 4K のカメラ (4x2) を同じ間隔で処理すると、1 vCPU 以上が要り、月 $50 を超えます (standard-2 で約 $65〜80)。
  ただし、この使い方は RTSP なので、そもそもクラウドには置けません。

## クラウドに置くときに要るもの

1. **Docker のイメージ**: 検出サーバー (Python + ONNX Runtime + OpenCV) に、一覧ファイル `models/latest.json` の版
   (今は poop-overhead v1) を Releases から取得してハッシュを確かめる手順を入れます (`scripts/prepare_web.py` と同じ一覧ファイル)。
2. **HTTPS**: Cloudflare Tunnel を VM から張れば、公開の IP アドレスを開けずに済みます (今の家の Mac と同じ形)。
3. **秘密情報**: `SERVER_API_TOKEN` と LINE / FCM の鍵は、各サービスの秘密情報の仕組みで渡します (イメージに入れない)。
4. **LINE に画像を付ける場合**: 画像の置き場所が要ります (S3、または S3 互換の Cloudflare R2。`storage.py` の S3)。
5. **プライバシー**: スマホの映像がクラウドに送られ、検出のあいだクラウドの上にあります。家の映像を外に出したくない
   ときは、ブラウザ内検出か、家のサーバーにします。

## 出典 (2026-12-02 確認)

- [Cloudflare Containers の料金](https://developers.cloudflare.com/containers/pricing/)・[制限](https://developers.cloudflare.com/containers/platform/limits/)・[概要](https://developers.cloudflare.com/containers/)
- [Cloudflare Workers の制限](https://developers.cloudflare.com/workers/platform/limits)・[Cloudflare の AI プラットフォーム](https://blog.cloudflare.com/ai-platform/)
- [Fly.io の料金](https://docs.fly.io/about/pricing)・[2026 年の料金の変更](https://fly.io/pricing-update/)・[CPU の性能 (共有 CPU の上限)](https://docs.fly.io/machines/cpu-performance)
- [AWS Lightsail の料金](https://aws.amazon.com/lightsail/pricing/)・[Lightsail の CPU の baseline](https://docs.aws.amazon.com/lightsail/latest/userguide/baseline-cpu-performance.html)
- [Oracle Cloud の Always Free](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
- [Google Cloud Run の課金の設定](https://docs.cloud.google.com/run/docs/configuring/billing-settings)・[料金](https://cloud.google.com/run/pricing) (読めなかった)
