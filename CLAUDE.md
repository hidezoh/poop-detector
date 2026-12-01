# poopcam

このプロジェクトの決まりは `AGENTS.md` にまとめている (Codex などのエージェントと共通)。
決まりは `AGENTS.md` に書き、ここには、この Mac で Claude Code が動くときの注意だけを書く。

@AGENTS.md

## この Mac での注意 (Claude Code)

- サンドボックスの中では、`gh`・`git push`・`wrangler`・`orca` (証明書・接続) と、Mac の GPU (MPS) が使えない。外で実行する。
- `.git/config` に書き込めないので、`git switch -c` には `--no-track` を付ける。ブランチを消したあとの設定の後始末は外で行う。
- `~/.npm` に書き込めないので、`npm_config_cache` を一時フォルダにする。
- zsh では、変数名に `path` を使わない (`PATH` が壊れる)。変数は単語に分かれないので、複数の値は配列にする。
- 家の映像は `training/dataset/` (Git 管理外) に置く。受け取り方: Google フォトの共有リンク (`curl` で取れる)、
  iCloud Drive (この Mac に同期される)、Google ドライブはリンク共有にしてもらう (連携のダウンロードは大きいファイルに向かない)。
