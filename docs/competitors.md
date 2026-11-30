# 競合調査 (2026-11-30)

古いスマホやカメラで犬のフンを見つけて通知する、という用途に近い製品・アプリ・OSS を、国内と海外に分けて調べました。
Web 検索で調べたものです。価格や機能は変わるので、使う前に各公式ページで確かめてください。

## 結論

**カメラの映像からフンそのものを見つけて、スマホに知らせる市販のアプリや製品は、国内にも海外にも見つかりませんでした。** 近いものは次の 4 種類です。

1. 排泄の動作や回数を知らせるもの (Furbo の有料のトイレ通知、アプリズムの SDog)
2. トイレシートの変化や出入りを知らせるもの (BrilliantPad SMART、同名の OSS `ysakae/poop-detector`)
3. フンをよける・拾うロボット (ロボット掃除機。庭用の回収ロボットは発売前)
4. 撮ったフンの写真から健康を判定するアプリ

古いスマホをペットカメラにするアプリ (Alfred など) はたくさんありますが、フンの検知機能はありません。
いちばん近い競合は、国内の OSS `ysakae/poop-detector` です (2026-11-08 に作られ、2026-11-30 にも更新されています)。

## 国内

| 名前 | 種類 | 何を知らせるか | poopcam との違い |
|---|---|---|---|
| [ysakae/poop-detector](https://github.com/ysakae/poop-detector) | OSS (MIT) | 室内のトイレシートを RTSP カメラで見張り、空のときの画像と比べて、変化が続いたら「排泄の可能性」を通知する (ntfy)。記録用の画面もある | **フンそのものは認識しない** (README に明記)。室内のトイレ専用で、精度はまだ測っていない |
| [アプリズム「SDog 排泄検知」](https://apprhythm.co.jp/ai%E3%82%A8%E3%83%83%E3%82%B8%E3%82%AB%E3%83%A1%E3%83%A9%E3%82%92%E4%BD%BF%E7%94%A8%E3%81%97%E3%81%9F%E7%8A%AC%E3%81%AE%E6%8E%92%E6%B3%84%E6%A4%9C%E7%9F%A5%E3%82%A2%E3%83%AB%E3%82%B4%E3%83%AA-2/) | ソラコムの AI カメラ「S+ Camera」用の有料アルゴリズム (2022-10 公開、[ソラコムの発表](https://blog.soracom.com/ja-jp/2022/11/30/aimarket_release_apprhythm/)) | 犬が排泄する**動作**を検知する | 専用のカメラと SIM が要り、法人向けに近い。今も提供しているかは確認できなかった |
| [いぬのきもち WEB の犬用 IoT トイレ](https://dog.benesse.ne.jp/withdog/content/?id=90478) (PR 記事) | トイレの機器 | 「トイレに乗りました」「おしっこしました」と通知する | センサーで判定する方式。製品名は確認できなかった |
| 自作の記事 ([Qiita: ラズパイ](https://qiita.com/RaspiKoubou/items/59f4ec31dbd0dd4bbfb9)、[Qiita: SwitchBot](https://qiita.com/tamina_ryosuke/items/52b38c32625d9215bf9e)、[技術書典の本](https://techbookfest.org/product/6308900951293952)) | 自作 | LINE への通知など | 「1 万円で LINE に知らせる」という本も出ており、自分で作りたい人がいることが分かる |
| [うんちスキャン](https://apps.apple.com/tr/app/%E3%81%86%E3%82%93%E3%81%A1%E3%82%B9%E3%82%AD%E3%83%A3%E3%83%B3-%E7%8A%AC%E7%8C%AB%E3%83%9A%E3%83%83%E3%83%88%E3%81%AE%E4%BE%BF%E3%81%A8%E9%A1%94%E5%86%99%E7%9C%9F%E3%81%A7ai%E5%81%A5%E5%BA%B7-%E4%BD%93%E8%AA%BF%E8%A8%98%E9%8C%B2/id6759829585) | アプリ | 撮ったフンの写真を AI が分析して、健康の点数を出す | 見つけて知らせるのではなく、健康の記録 |

参考までに、猫用の IoT トイレには [toletta](https://jp.tolettacat.com/blogs/toletta-blog/toletta-detail-function) やシャープの[ペットケアモニター](https://petlives.jp/report/19017)があり、体重や尿量を量れます。犬用では、ここまでの製品は見つかりませんでした。

## 海外

| 名前 | 種類 | 何を知らせるか | poopcam との違い |
|---|---|---|---|
| [Furbo](https://furbo.com/pages/furbo-nanny-features) (台湾の Tomofun。日本でも販売) | ペットカメラと有料サービス (Nanny) | 「異常行動」の一つとして Potty (トイレ) を知らせる。[ヘルプ](https://help.furbo.com/hc/en-au/articles/36914117279001-What-is-Smart-Alerts)では「1 時間に 2 回の過度なトイレ」で通知する。日本では 2021 年 12 月に[トイレ通知の β 版](https://prtimes.jp/main/html/rd/p/000000061.000018477.html)を公開した | 毎回のフンではなく**回数の異常**を知らせる。[料金ページ](https://www.furbo.com/plans)の米国の表示は Standard 9.99 ドル・Premium 12.49 ドル (月払いと思われる)。室内向け |
| [BrilliantPad SMART](https://www.brilliantpad.com/products/smart-indoor-dog-potty) (米国。[日本でも販売](https://oft-store.com/products/7200)) | カメラ付きの自動犬トイレ | トイレへの出入りを通知する。PoopAI が脱水や軟便を知らせる | 自社のトイレの上だけ。アプリは英語のみ |
| [Roomba j7+](https://www.popsci.com/technology/irobot-roomba-new-pet-poop-feature/) / Roborock など | ロボット掃除機 | 室内のフンを避け、障害物の写真をアプリに送る | 目的は避けることで、知らせる機能ではない |
| [PoopBot (PetBotics)](https://petbotics.net/) | 庭のフンを拾うロボット | カメラでフンを見つけて回収する | 発売前で、Kickstarter の早期価格が 2,699 ドル。性能は売り手の説明だけ。[Beetl](https://petguide.com/blog/dog/coming-soon-beetl-the-poop-picking-robot/) は 2019 年の構想のまま、発売されていない |
| [Dog-Poop-Tracker](https://github.com/wengjiyao/Dog-Poop-Tracker) | OSS | YOLOv8 で犬を見つけ、別の分類器で排泄しているかを判定して、庭での排泄を記録する | 2025 年 1 月から更新がなく、スターは 5 |
| [Caleb Olson さんの自作](https://www.hackster.io/news/cleaning-up-with-ai-e81c72b73811) / [Poopcopter](https://petapixel.com/2024/10/01/the-poopcopter-uses-an-ai-camera-to-pick-up-dog-mess/) | 個人の試作 | 防犯カメラと AI で排泄の場所を記録し、レーザーで示す。ドローンで回収する試作もある | 試作品で、売られていない |
| [Alfred](https://apps.apple.com/app/966460837) / [PawPeek](https://mwm.ai/apps/pawpeek-pet-camera/6789409150) / [Dogibo](https://apps.apple.com/app/id1588247090) / [Barkio](https://apps.apple.com/jp/app/barkio-%E7%8A%AC%E7%94%A8%E3%81%8A%E7%95%99%E5%AE%88%E7%95%AA%E3%82%AB%E3%83%A1%E3%83%A9/id1362484782) など | 古いスマホをペットカメラにするアプリ (日本語版のあるものも多い) | 動きや人・ペットの検知、吠え声 | **フンの検知はない**。Alfred は[無料で、有料プランは月 700 円](https://www.lifehacker.jp/article/2303-lht-alfred-camera-home-security-camera/) |
| [Whistle Poop Scan](https://whistle.com/pages/poop-scan) / [Mars Poopscan](https://www.mars.com/poopscan-science) / [Snappoo](https://daisypet.ai/blog/snappoo-dog-poop-tracking-app-launched) | アプリ | 撮ったフンの写真から状態を判定する | 健康の記録 |

## poopcam の立ち位置

**強み (今のところ、ほかにないもの)**

- フンそのものを見つけるので、庭や屋外にも使える
- 古いスマホのブラウザだけで動き、アプリのインストールが要らない
- 映像を端末の外に出さずに検出できる
- LINE に通知できる。無料の OSS

**弱いところ**

- 屋外での精度: 学習データは室内の写真で、学習に使っていない屋外の写真では 8 枚中 5 枚しか検出できなかった
- 録画や履歴を見る画面がない
- サーバーで検出する場合は、導入に手間がかかる
- アプリストアにない

**使えそうなもの**: [ScatSpotter](https://arxiv.org/abs/2412.16473) は、屋外の犬のフンの画像 9,000 枚以上を集めたデータセットです。CC BY 4.0 で、[WACV 2026 のワークショップ](https://openaccess.thecvf.com/content/WACV2026W/WasteVision/html/Crall_ScatSpotter_A_Dog_Poop_Detection_Dataset_WACVW_2026_paper.html)でも発表されています。屋外での精度を上げるのに使えそうです (クレジットの表示が要ります。論文の補足資料によると、Roboflow など他のサイトの画像は、この CC BY 4.0 の対象ではありません)。

**名前の重複**: `ysakae/poop-detector` と旧名 `hidezoh/poop-detector` が、検索で紛れていました。これが、名前を poopcam に変えた理由です。

## 確かめられなかったこと

- **Furbo**: 日本の現在の料金と、どのプランでトイレ通知が使えるか。2025 年 11 月に料金改定の案内があり、その後の料金は確かめられなかった。
- **Petlibro Scout**: トイレの利用を記録できるかは、情報が食い違っている。食事・飲水・トイレを記録するという記事と、トイレの検知は猫用トイレ「Luma」の機能だという情報がある。
- **アプリズムの SDog**: 今も提供しているか。
- **国内の犬用 IoT トイレ**: 製品名 (PR 記事だけだった)。
- **[poopalert.net](https://www.poopalert.net/product-specs)**: 首輪で排泄を予測する、熱で地面のフンを探す、と書いているが、売り手のページしかなく、実在や販売状況は確かめられなかった。
- **全体**: 製品の性能や価格の多くは、メーカーや販売店の説明に基づいている。
