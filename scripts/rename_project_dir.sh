#!/usr/bin/env bash
# プロジェクトのディレクトリ名を変える (poop-detector → poopcam)。
# Orca の登録の付け替え、.venv の作り直し、Claude の履歴の引っ越しまでまとめて行う。
# 改名が済んだら、このスクリプトは消してよい。
#
# 使い方:
#   1. Claude のセッション、このプロジェクトの Orca のターミナル、dev サーバを閉じる
#   2. Orca の外の普通のターミナル (Terminal.app など) を開き、プロジェクトの外 (cd ~) に移る
#   3. 先に、やることと確認の結果だけを見る:  scripts/rename_project_dir.sh --dry-run
#   4. 実行する:                              scripts/rename_project_dir.sh
#
# やること (この順):
#   1. 事前の確認   動いているプロセス、今いる場所、Git の状態、リモート URL、Orca への接続
#   2. Orca から隠す        orca repo hide   (Orca の CLI には削除コマンドがないため、隠す)
#   3. 名前を変える          mv
#   4. 後始末       git worktree の修復、.venv の作り直し (入れていた extras も引き継ぐ)、旧パスの記述の検索
#   5. Claude の履歴を新しい名前の場所へ移す (~/.claude と Orca のプロファイル)
#   6. Orca に新しい場所を登録する   orca repo add --path
#   7. 動作の確認
# 途中で止まったら、原因を直して同じコマンドをもう一度実行すると、続きから進む。
# bash 3.2 (macOS の標準) で動くように書いている。

set -euo pipefail

DEFAULT_OLD="$HOME/development/poop-detector"
DEFAULT_NEW="$HOME/development/poopcam"
OLD_DIR="$DEFAULT_OLD"
NEW_DIR="$DEFAULT_NEW"
DRY_RUN=0
ASSUME_YES=0
SKIP_ORCA=0
SKIP_CLAUDE=0
SKIP_VENV=0
VERIFY=0
EXTRAS_OPT=""
VERIFY_FAILED=0    # 確認が失敗しても、改名はすでに済んでいる。最後まで進み、終了コードだけ 1 にする

PROG="${RENAME_PROJECT_DIR_REEXEC:-$(basename "$0")}"
STARTED=0          # 実際に変更を始めたら 1
HIDDEN_ID=""       # Orca から隠したプロジェクトの id (戻すときに使う)
ORCA_READY=0       # Orca に繋がったら 1
ORCA_MANUAL=0      # Orca の手順を手動でやってもらう必要があれば 1

say()  { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
note() { printf '    %s\n' "$*"; }
warn() { printf '警告: %s\n' "$*" >&2; }
die()  { printf 'エラー: %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<EOF
使い方: $PROG [オプション]

プロジェクトのディレクトリ名を変える。Orca の登録の付け替え、.venv の作り直し、
Claude の履歴の引っ越しを含む。Orca の外のターミナルで、Claude のセッションを閉じてから実行する。

オプション:
  --old DIR           今のディレクトリ (既定: $DEFAULT_OLD)
  --new DIR           新しいディレクトリ (既定: $DEFAULT_NEW)
  -n, --dry-run       何も変えず、やることと確認の結果だけを表示する
  -y, --yes           確認の質問に答えずに進める
  --skip-orca         Orca の「隠す」「登録」をしない
  --skip-claude-data  Claude の履歴を移さない
  --skip-venv         .venv を作り直さない
  --extras LIST       .venv に入れる追加の依存 (pyproject の extras をカンマ区切りで。none で何も入れない)。
                      省略すると、今の .venv に入っているものを調べて引き継ぐ (dev は常に入れる)
  --verify            最後に pytest を実行する
  -h, --help          この説明を表示する

環境変数:
  RENAME_CLAUDE_ROOTS  Claude の履歴の置き場所 (コロン区切り)。
                       既定は ~/.claude/projects と、Orca のプロファイルの projects
EOF
}

# ---------- 引数 ----------

ORIG_ARGS=("$@")
while [ $# -gt 0 ]; do
  case "$1" in
    --old) [ $# -ge 2 ] || die "--old にはディレクトリを指定してください"; OLD_DIR=$2; shift 2 ;;
    --new) [ $# -ge 2 ] || die "--new にはディレクトリを指定してください"; NEW_DIR=$2; shift 2 ;;
    -n|--dry-run) DRY_RUN=1; shift ;;
    -y|--yes) ASSUME_YES=1; shift ;;
    --skip-orca) SKIP_ORCA=1; shift ;;
    --skip-claude-data) SKIP_CLAUDE=1; shift ;;
    --skip-venv) SKIP_VENV=1; shift ;;
    --extras) [ $# -ge 2 ] || die "--extras には名前をカンマ区切りで指定してください (例: dev,training,s3)"; EXTRAS_OPT=$2; shift 2 ;;
    --verify) VERIFY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "知らない引数です: $1 (--help で使い方を表示)" ;;
  esac
done

# 末尾の / を除き、絶対パスにする (存在しなくてよい)
abspath() {
  local p=$1
  case "$p" in /*) ;; *) p="$PWD/$p" ;; esac
  while [ "$p" != "/" ] && [ "${p%/}" != "$p" ]; do p=${p%/}; done
  printf '%s' "$p"
}

case "$EXTRAS_OPT" in *[!A-Za-z0-9._,-]*) die "--extras に使えない文字があります: $EXTRAS_OPT" ;; esac

OLD_DIR=$(abspath "$OLD_DIR")
NEW_DIR=$(abspath "$NEW_DIR")
if [ -d "$OLD_DIR" ]; then OLD_DIR=$(cd "$OLD_DIR" && pwd -P); fi   # Orca の登録も実パス

case "$OLD_DIR" in /|"$HOME") die "今のディレクトリが危険な場所です: $OLD_DIR" ;; esac
[ "$OLD_DIR" != "$NEW_DIR" ] || die "今と新しいディレクトリが同じです"
case "$NEW_DIR/" in "$OLD_DIR"/*) die "新しいディレクトリが今のディレクトリの中にあります" ;; esac
[ -d "$(dirname "$NEW_DIR")" ] || die "新しいディレクトリの親がありません: $(dirname "$NEW_DIR")"

# このスクリプトが改名するディレクトリの中にあるときは、一時ファイルにコピーして、そちらで動かす
# (動いている途中で自分のファイルごと移動しないように)
SCRIPT_SRC="${BASH_SOURCE[0]}"
SCRIPT_PATH="$(cd "$(dirname "$SCRIPT_SRC")" && pwd -P)/$(basename "$SCRIPT_SRC")"
if [ -z "${RENAME_PROJECT_DIR_REEXEC:-}" ]; then
  case "$SCRIPT_PATH" in
    "$OLD_DIR"/*)
      tmp_script=$(mktemp "${TMPDIR:-/tmp}/rename_project_dir.XXXXXX")
      cp "$SCRIPT_PATH" "$tmp_script"
      RENAME_PROJECT_DIR_REEXEC="$(basename "$SCRIPT_PATH")" exec bash "$tmp_script" ${ORIG_ARGS[@]+"${ORIG_ARGS[@]}"}
      ;;
  esac
fi

unset VIRTUAL_ENV   # 別の venv が有効なままだと、uv がそちらに入れてしまう

# ---------- 道具 ----------

# 実行するコマンドを表示し、dry-run でなければ実行する
run() {
  local arg
  printf '  $'
  for arg in "$@"; do printf ' %q' "$arg"; done
  printf '\n'
  if [ "$DRY_RUN" -eq 0 ]; then
    "$@"
  fi
}

confirm() {
  if [ "$ASSUME_YES" -eq 1 ] || [ "$DRY_RUN" -eq 1 ]; then return 0; fi
  local ans
  printf '%s [y/N] ' "$1"
  read -r ans || ans=""
  case "$ans" in y|Y|yes|YES) return 0 ;; *) return 1 ;; esac
}

on_exit() {
  local code=$?
  if [ -n "${RENAME_PROJECT_DIR_REEXEC:-}" ]; then rm -f "$0"; fi
  if [ "$code" -ne 0 ] && [ "$STARTED" -eq 1 ] && [ "$DRY_RUN" -eq 0 ]; then
    {
      printf '\n途中で止まりました (終了コード %s)。今の状態:\n' "$code"
      if [ -d "$OLD_DIR" ]; then printf '  今のディレクトリ: あり (%s)\n' "$OLD_DIR"; else printf '  今のディレクトリ: なし (%s)\n' "$OLD_DIR"; fi
      if [ -d "$NEW_DIR" ]; then printf '  新しいディレクトリ: あり (%s)\n' "$NEW_DIR"; else printf '  新しいディレクトリ: なし (%s)\n' "$NEW_DIR"; fi
      printf '続けるには、原因を直して、同じコマンドをもう一度実行してください (済んだ手順は飛ばします)。\n'
      printf 'やめて元に戻すには:\n'
      if [ -d "$NEW_DIR" ] && [ ! -d "$OLD_DIR" ]; then printf '  mv %q %q\n' "$NEW_DIR" "$OLD_DIR"; fi
      if [ -n "$HIDDEN_ID" ]; then printf '  orca repo unhide --repo id:%s\n' "$HIDDEN_ID"; fi
    } >&2
  fi
}
trap on_exit EXIT

# Claude Code が履歴の置き場所に使うキー (パスの英数字以外を - にしたもの)
claude_key() { printf '%s' "$1" | sed 's/[^A-Za-z0-9]/-/g'; }

claude_roots() {
  if [ -n "${RENAME_CLAUDE_ROOTS:-}" ]; then
    printf '%s\n' "$RENAME_CLAUDE_ROOTS" | tr ':' '\n'
    return 0
  fi
  printf '%s\n' "$HOME/.claude/projects"
  local d
  for d in "$HOME/Library/Application Support/orca/claude-profiles"/*/home/projects; do
    if [ -d "$d" ]; then printf '%s\n' "$d"; fi
  done
}

# プロジェクトの extras のうち、Python $1 の環境に入っているものをカンマ区切りで表示する (なければ空)。
# editable install のメタデータ (direct_url.json) で旧・新どちらかのパスを指すパッケージを探し、
# extras ごとに「必要なパッケージがすべて入っている」ものを選ぶ。見つからなければ終了コード 3。
# 目安なので、環境マーカー付きの依存などは取りこぼすことがある (その場合は --extras で指定する)。
detect_extras() {
  "$1" -I - "$OLD_DIR" "$NEW_DIR" <<'PYEOF'
import json
import re
import sys
from importlib import metadata
from urllib.parse import unquote


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


where = {p.rstrip("/") for p in sys.argv[1:]}
installed = set()
mine = None
for d in metadata.distributions():
    name = d.metadata["Name"]
    if not name:
        continue
    installed.add(norm(name))
    try:
        url = unquote(json.loads(d.read_text("direct_url.json") or "{}").get("url", ""))
    except Exception:
        continue
    if url.startswith("file://") and url[7:].rstrip("/") in where:
        mine = d
if mine is None:
    sys.exit(3)
own = norm(mine.metadata["Name"])
need = {norm(e): set() for e in (mine.metadata.get_all("Provides-Extra") or [])}
for req in mine.requires or []:
    m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", req)
    em = re.search(r"extra\s*==\s*['\"]([^'\"]+)['\"]", req)
    if m and em and norm(m.group(1)) != own and norm(em.group(1)) in need:
        need[norm(em.group(1))].add(norm(m.group(1)))
print(",".join(sorted(e for e, pkgs in need.items() if pkgs and pkgs <= installed)))
PYEOF
}

# Orca に登録されたプロジェクトのうち、パスが $1 のものの id を表示する (なければ何も表示しない)
orca_repo_id_for_path() {
  orca repo list --json 2>/dev/null | python3 -I -c '
import json, os, sys
target = os.path.realpath(sys.argv[1])
try:
    repos = (json.load(sys.stdin).get("result") or {}).get("repos") or []
except Exception:
    repos = []
for r in repos:
    p = r.get("path") or ""
    if p == sys.argv[1] or os.path.realpath(p) == target:
        print(r.get("id", ""))
        break
' "$1" || true
}

# ---------- 状態の判定 ----------

if [ -d "$OLD_DIR" ] && [ ! -e "$NEW_DIR" ]; then
  MODE=fresh;  CUR_DIR=$OLD_DIR
elif [ ! -e "$OLD_DIR" ] && [ -d "$NEW_DIR" ]; then
  MODE=resume; CUR_DIR=$NEW_DIR   # すでに mv 済み。続きから進める
else
  die "ディレクトリの状態が想定と違います。今: $OLD_DIR / 新: $NEW_DIR (両方ある、またはどちらもない)"
fi

if [ "$DRY_RUN" -eq 1 ]; then say "(dry-run: 確認だけ行い、何も変更しません)"; fi
say "今のディレクトリ:   $OLD_DIR"
say "新しいディレクトリ: $NEW_DIR"
if [ "$MODE" = resume ]; then say "モード: 続き (すでに $NEW_DIR に移動済み)"; fi

# ---------- 1. 事前の確認 ----------

step "1. 事前の確認"
PROBLEMS=()

if [ "$MODE" = fresh ]; then
  phys_pwd=$(pwd -P)
  case "$PWD/" in "$OLD_DIR"/*) PROBLEMS+=("今いる場所 ($PWD) が改名するディレクトリの中です。cd ~ で外に出てから実行してください") ;; esac
  case "$phys_pwd/" in "$OLD_DIR"/*) PROBLEMS+=("今いる場所 ($phys_pwd) が改名するディレクトリの中です。cd ~ で外に出てから実行してください") ;; esac
  [ -w "$(dirname "$OLD_DIR")" ] || PROBLEMS+=("$(dirname "$OLD_DIR") に書き込めません")
fi

# そのディレクトリを使っているプロセス (作業ディレクトリ・コマンドの引数)
ps_out=$(ps -axo pid=,command= 2>/dev/null || true)
# このスクリプト自身 (と、その子プロセス) は数えない。--old で旧パスを渡すと、コマンドラインに入るため
busy_cmd=$(printf '%s\n' "$ps_out" | awk -v old="$CUR_DIR" -v me="$$" -v pp="$PPID" \
  'index($0, old) > 0 && index($0, "rename_project_dir") == 0 && $1 != me && $1 != pp { print "      pid " $0 }' \
  | cut -c1-150 || true)
busy_cwd=$(lsof -w -d cwd -Fpcn 2>/dev/null | awk -v old="$CUR_DIR" '
  /^p/ { pid = substr($0, 2) }
  /^c/ { cmd = substr($0, 2) }
  /^n/ { n = substr($0, 2); if (n == old || index(n, old "/") == 1) print "      pid " pid " (" cmd ") の作業ディレクトリ: " n }' || true)
if [ -n "$busy_cmd$busy_cwd" ]; then
  busy_msg="このディレクトリを使っているプロセスがあります。閉じてから実行してください (Claude のセッション、Orca のターミナル、dev サーバなど):"
  if [ -n "$busy_cwd" ]; then busy_msg="$busy_msg"$'\n'"$busy_cwd"; fi
  if [ -n "$busy_cmd" ]; then busy_msg="$busy_msg"$'\n'"$busy_cmd"; fi
  PROBLEMS+=("$busy_msg")
fi

# Git の状態 (改名しても未コミットの変更は失われない。知らせるだけ)
if git -C "$CUR_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  branch=$(git -C "$CUR_DIR" branch --show-current 2>/dev/null || true)
  dirty=$(git -C "$CUR_DIR" status --porcelain 2>/dev/null | wc -l | tr -d ' ')
  note "Git: ブランチ ${branch:-(detached)} / 未コミットの変更 ${dirty} 件 (改名しても失われません)"
  remote=$(git -C "$CUR_DIR" remote get-url origin 2>/dev/null || true)
  case "$remote" in
    *poop-detector*) warn "origin が旧名のままです ($remote)。GitHub が転送するので動きますが、改名後に git remote set-url origin <新しい URL> を勧めます" ;;
    "") warn "origin がありません" ;;
    *) note "origin: $remote" ;;
  esac
else
  PROBLEMS+=("$CUR_DIR は Git のリポジトリではありません")
fi

# 必要なコマンド
command -v git >/dev/null 2>&1 || PROBLEMS+=("git がありません")
if [ "$SKIP_VENV" -eq 0 ] && ! command -v uv >/dev/null 2>&1 && ! command -v python3 >/dev/null 2>&1; then
  PROBLEMS+=(".venv を作り直す uv も python3 もありません (--skip-venv で省略できます)")
fi

# Orca
if [ "$SKIP_ORCA" -eq 1 ]; then
  note "Orca: --skip-orca のため触りません"
elif ! command -v orca >/dev/null 2>&1; then
  warn "orca コマンドがありません。Orca の手順は最後に手動で行ってください"
elif ! command -v python3 >/dev/null 2>&1; then
  warn "python3 がないため Orca の登録を調べられません。Orca の手順は最後に手動で行ってください"
elif orca status >/dev/null 2>&1; then
  ORCA_READY=1
  note "Orca: 接続できました"
else
  warn "Orca に繋がりません (起動していない?)。Orca の手順は最後に手動で行ってください"
fi
if [ "$SKIP_ORCA" -eq 0 ] && [ "$ORCA_READY" -eq 0 ]; then ORCA_MANUAL=1; fi

if [ ${#PROBLEMS[@]} -gt 0 ]; then
  say ""
  say "実行を止める理由:"
  for p in "${PROBLEMS[@]}"; do say "  - $p"; done
  if [ "$DRY_RUN" -eq 1 ]; then
    say "  (dry-run のため続けます。実際に実行すると、ここで止まります)"
  else
    exit 1
  fi
else
  note "問題は見つかりませんでした"
fi

step "実行する内容"
if [ "$MODE" = fresh ]; then
  note "Orca から $(basename "$OLD_DIR") を隠す → mv → .venv の作り直し → Claude の履歴を移す → Orca に $(basename "$NEW_DIR") を登録"
else
  note ".venv の作り直し → Claude の履歴を移す → Orca に $(basename "$NEW_DIR") を登録 (mv は済み)"
fi
confirm "この内容で実行しますか?" || die "中止しました (何も変えていません)"
STARTED=1

# ---------- 2. Orca から隠す ----------

step "2. Orca から $(basename "$OLD_DIR") を隠す"
if [ "$SKIP_ORCA" -eq 1 ]; then
  note "(--skip-orca のため省略)"
elif [ "$ORCA_READY" -eq 0 ]; then
  note "(Orca に繋がらないため省略。最後の手動の手順を参照)"
else
  old_id=$(orca_repo_id_for_path "$OLD_DIR")
  if [ -z "$old_id" ]; then
    note "Orca に $OLD_DIR の登録は見つかりません (未登録、またはすでに処理済み)"
  else
    note "Orca の repo id: $old_id"
    if run orca repo hide --repo "id:$old_id"; then
      if [ "$DRY_RUN" -eq 0 ]; then HIDDEN_ID=$old_id; fi
    else
      warn "Orca から隠せませんでした。続けますが、最後に Orca の画面で旧プロジェクトを外してください"
      ORCA_MANUAL=1
    fi
  fi
fi

# ---------- 3. 名前を変える ----------

step "3. ディレクトリの名前を変える"
if [ "$MODE" = fresh ]; then
  run mv "$OLD_DIR" "$NEW_DIR"
  if [ "$DRY_RUN" -eq 0 ]; then CUR_DIR=$NEW_DIR; fi
else
  note "すでに $NEW_DIR にあります (省略)"
fi

# ---------- 4. 後始末 ----------

step "4. 改名に伴う後始末"

# 4-1. リンクした git worktree の接続を直す
# 本体と、旧ディレクトリの中にある worktree の両方が動くと、引数なしの git worktree repair は
# 成功を返しても入れ子の worktree を直さない。入れ子の新しいパスを渡す必要がある。
# mv のあとの worktree list には旧パスが残っているので、そこから新しいパスを求める。
linked=0
nested_new=()
first=1
while IFS= read -r line; do
  case "$line" in
    "worktree "*)
      wt=${line#worktree }
      if [ "$first" -eq 1 ]; then first=0; continue; fi   # 最初は本体
      linked=$((linked + 1))
      case "$wt" in
        "$OLD_DIR"/*) nested_new+=("$NEW_DIR${wt#"$OLD_DIR"}") ;;
        "$NEW_DIR"/*) nested_new+=("$wt") ;;
      esac ;;
  esac
done < <(git -C "$CUR_DIR" worktree list --porcelain 2>/dev/null || true)

if [ "$linked" -gt 0 ]; then
  note "リンクした worktree が ${linked} 件あります (うち旧ディレクトリの中は ${#nested_new[@]} 件)。接続を直します"
  run git -C "$NEW_DIR" worktree repair ${nested_new[@]+"${nested_new[@]}"}
  if [ "$DRY_RUN" -eq 0 ]; then
    # repair は成功を返しても直っていないことがあるので、実際に開けるか確かめる
    wt=""
    while IFS= read -r line; do
      case "$line" in
        "worktree "*)
          wt=${line#worktree }
          if [ -e "$wt" ] && ! git -C "$wt" rev-parse --git-dir >/dev/null 2>&1; then
            warn "worktree の接続が壊れたままです: $wt"
            VERIFY_FAILED=1
          fi ;;
        prunable*)
          warn "worktree のディレクトリが見つかりません: $wt (不要なら git worktree prune で消せます)" ;;
      esac
    done < <(git -C "$NEW_DIR" worktree list --porcelain 2>/dev/null || true)
  fi
else
  note "リンクした worktree はありません (git worktree repair は不要)"
fi

# 4-2. .venv の作り直し (shebang と editable install の .pth に絶対パスが入っているため、移すと壊れる)
if [ "$SKIP_VENV" -eq 1 ]; then
  note "(--skip-venv のため省略) 後で: cd $NEW_DIR && uv venv && uv pip install -e '.[dev]' (training や s3 を使っていたならそれも)"
else
  # 追加の依存 (extras): .[dev] だけを入れ直すと、入れていた s3 / training などが消える。
  # 作り直す前の .venv に何が入っているかを調べて、引き継ぐ
  if [ -n "$EXTRAS_OPT" ]; then
    extras=$EXTRAS_OPT
    if [ "$extras" = none ]; then extras=""; fi
    note "追加の依存 (--extras で指定): ${extras:-なし}"
  else
    detected=""
    if [ ! -x "$CUR_DIR/.venv/bin/python" ]; then
      note "今の .venv はありません。追加の依存は dev だけを入れます"
    elif detected=$(detect_extras "$CUR_DIR/.venv/bin/python" 2>/dev/null); then
      note "今の .venv に入っている追加の依存: ${detected:-なし}"
    else
      detected=""
      warn "今の .venv から追加の依存を調べられませんでした。dev だけを入れます (足りなければ --extras dev,training,s3 のように指定して、もう一度実行してください)"
    fi
    extras=$(printf '%s\n' dev ${detected//,/ } | awk '!seen[$0]++' | tr '\n' ',' | sed 's/,$//')
    note "入れる追加の依存: $extras"
  fi
  ext_suffix=""
  if [ -n "$extras" ]; then ext_suffix="[$extras]"; fi

  py_ver=""
  if [ -f "$CUR_DIR/.venv/pyvenv.cfg" ]; then
    py_ver=$(sed -n 's/^version_info = \([0-9][0-9]*\.[0-9][0-9]*\).*/\1/p' "$CUR_DIR/.venv/pyvenv.cfg" | head -1)
    run rm -rf "$NEW_DIR/.venv"
  else
    note "今の .venv は見つかりません (新しく作ります)"
  fi
  if command -v uv >/dev/null 2>&1; then
    uv_venv=(uv --directory "$NEW_DIR" venv)
    if [ -n "$py_ver" ]; then uv_venv+=(--python "$py_ver"); fi
    run "${uv_venv[@]}"
    # --python で入れ先を決める (--directory は "." を新しいディレクトリにする)
    run uv --directory "$NEW_DIR" pip install --python "$NEW_DIR/.venv/bin/python" -e ".$ext_suffix"
  else
    warn "uv がないので python3 -m venv で作ります"
    run python3 -m venv "$NEW_DIR/.venv"
    run "$NEW_DIR/.venv/bin/pip" install -e "$NEW_DIR$ext_suffix"
  fi
fi

# 4-3. 旧パスを書いたファイルが残っていないか (報告だけ。自動では直さない)
stale=$(grep -rIlF --exclude-dir=.git --exclude-dir=.venv --exclude-dir=node_modules --exclude-dir=vendor \
  --exclude-dir=captures --exclude-dir=runs --exclude-dir=.pytest_cache --exclude-dir=.ruff_cache \
  --exclude-dir=__pycache__ -- "$OLD_DIR" "$CUR_DIR" 2>/dev/null || true)
if [ -n "$stale" ]; then
  warn "旧パス ($OLD_DIR) を書いたファイルがあります。必要なら直してください:"
  printf '%s\n' "$stale" | sed 's/^/      /' >&2
else
  note "旧パスを書いたファイルは見つかりませんでした"
fi

# ---------- 5. Claude の履歴 ----------

step "5. Claude の履歴を新しい名前の場所へ移す"
if [ "$SKIP_CLAUDE" -eq 1 ]; then
  note "(--skip-claude-data のため省略。移さないと claude --resume で古いセッションが出ません)"
else
  old_key=$(claude_key "$OLD_DIR")
  new_key=$(claude_key "$NEW_DIR")
  moved_any=0
  while IFS= read -r root; do
    [ -n "$root" ] || continue
    if [ ! -d "$root/$old_key" ]; then continue; fi
    if [ -e "$root/$new_key" ]; then
      warn "移し先がすでにあるため省略します: $root/$new_key"
      continue
    fi
    run mv "$root/$old_key" "$root/$new_key"
    moved_any=1
  done < <(claude_roots)
  if [ "$moved_any" -eq 0 ]; then note "移す履歴は見つかりませんでした"; fi
fi

# ---------- 6. Orca に登録する ----------

step "6. Orca に $(basename "$NEW_DIR") を登録する"
if [ "$SKIP_ORCA" -eq 1 ]; then
  note "(--skip-orca のため省略)"
elif [ "$ORCA_READY" -eq 0 ]; then
  note "(Orca に繋がらないため省略。最後の手動の手順を参照)"
else
  new_id=$(orca_repo_id_for_path "$NEW_DIR")
  if [ -n "$new_id" ]; then
    note "すでに登録されています (repo id: $new_id)"
  elif [ "$DRY_RUN" -eq 1 ]; then
    run orca repo add --path "$NEW_DIR"
  else
    if run orca repo add --path "$NEW_DIR"; then
      new_id=$(orca_repo_id_for_path "$NEW_DIR")
      if [ -n "$new_id" ]; then
        note "登録できました (repo id: $new_id)"
      else
        warn "orca repo add は成功しましたが、一覧に見つかりません。Orca の画面で確かめてください"
        ORCA_MANUAL=1
      fi
    else
      warn "Orca に登録できませんでした。最後の手動の手順で追加してください"
      ORCA_MANUAL=1
    fi
  fi
fi

# ---------- 7. 動作の確認 ----------

step "7. 動作の確認"
if [ "$DRY_RUN" -eq 1 ]; then
  note "(dry-run のため省略)"
else
  git -C "$NEW_DIR" status -sb | sed -n '1,3p' | sed 's/^/    /'   # head は SIGPIPE で pipefail に当たるので使わない
  if [ "$SKIP_VENV" -eq 0 ] && [ -x "$NEW_DIR/.venv/bin/python" ] && [ -d "$NEW_DIR/src/poopcam" ]; then
    if ! "$NEW_DIR/.venv/bin/python" -c 'import poopcam; print("    import poopcam OK:", poopcam.__file__)'; then
      warn "新しい .venv で import poopcam に失敗しました"
      VERIFY_FAILED=1
    fi
  fi
  if [ "$VERIFY" -eq 1 ]; then
    if [ -x "$NEW_DIR/.venv/bin/python" ]; then
      vrc=0
      vout=$(cd "$NEW_DIR" && .venv/bin/python -m pytest -q 2>&1) || vrc=$?
      printf '%s\n' "$vout" | tail -3 | sed 's/^/    /'
      if [ "$vrc" -ne 0 ]; then
        warn "pytest が失敗しました (終了コード $vrc)"
        VERIFY_FAILED=1
      fi
    else
      warn "--verify を指定しましたが、$NEW_DIR/.venv がありません"
      VERIFY_FAILED=1
    fi
  fi
fi

# ---------- まとめ ----------

step "完了"
say "新しい場所: $NEW_DIR"
say ""
say "残りの作業 (手動):"
if [ "$ORCA_MANUAL" -eq 1 ] && [ "$SKIP_ORCA" -eq 0 ]; then
  say "  - Orca を開き、旧プロジェクト ($(basename "$OLD_DIR")) をサイドバーから外し、"
  say "    「プロジェクトを追加」で $NEW_DIR を追加する (CLI なら: orca repo hide / orca repo add --path)"
fi
say "  - Orca で $(basename "$NEW_DIR") を選び、そこで Claude のセッションを新しく始める"
say "  - 旧プロジェクトは Orca に隠した状態で残る (CLI に削除コマンドがない)。画面に削除の操作があれば消してよい"
say "  - Orca の作業カード (状態・コメント・リンクした PR) は、新しい登録には引き継がれない"
say "  - Claude に出した許可 (~/.claude.json の projects) は移していない。初回に聞かれたらもう一度許可する"
say "  - エディタの最近のプロジェクト、シェルの alias、ブックマークなど、旧パスを覚えている場所を直す"

if [ "$VERIFY_FAILED" -eq 1 ]; then
  say ""
  warn "動作の確認で失敗がありました (上の「7. 動作の確認」を参照)。改名そのものは済んでいます"
  exit 1
fi
