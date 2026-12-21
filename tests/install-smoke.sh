#!/usr/bin/env bash
# install.sh 生命週期 smoke：全量安裝 → 冪等 → 清除陳舊 → 名稱選取
# → 衝突保護（實體目錄／外來連結）→ dry-run → 卸載 → 目標乾淨。
# 可本機執行（Linux/macOS）；CI 亦會呼叫。
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
BASE="$(mktemp -d "${TMPDIR:-/tmp}/loren-skills-smoke.XXXXXX")"
TARGET="$BASE/skills"
OUTSIDE="$BASE/outside"
trap 'rm -rf -- "$BASE"' EXIT

fail=0
ok()  { printf '[OK]   %s\n' "$1"; }
bad() { printf '[FAIL] %s\n' "$1" >&2; fail=1; }

check_link() { # $1=連結 $2=預期目標 $3=標籤
  if [ -L "$1" ] && [ "$(readlink "$1")" = "$2" ]; then
    ok "$3 連結指向正確"
  else
    bad "$3 未建立連結或指向錯誤"
  fi
}

check_no_link() { # $1=連結 $2=標籤
  if [ -e "$1" ] || [ -L "$1" ]; then bad "$2 仍存在"; else ok "$2 已移除"; fi
}

count_links() {
  find "$1" -maxdepth 1 -type l 2>/dev/null | wc -l
}

# ---- 1) 偵測技能與外來素材 --------------------------------------------------
skills=()
for d in "$ROOT"/*/; do
  [ -f "${d}SKILL.md" ] && skills+=("${d%/}")
done
if [ "${#skills[@]}" -eq 0 ]; then bad "找不到技能"; exit 1; fi
ok "偵測到 ${#skills[@]} 個技能"

mkdir -p "$TARGET/foreign-copy" "$OUTSIDE"
printf 'outside\n' > "$OUTSIDE/keep.txt"
ln -s "$OUTSIDE" "$TARGET/foreign-link"

# ---- 2) 全量安裝 ------------------------------------------------------------
"$ROOT/install.sh" --target "$TARGET" >/dev/null
for s in "${skills[@]}"; do
  name="${s##*/}"
  check_link "$TARGET/$name" "$s" "$name"
done
if [ -d "$TARGET/foreign-copy" ] && [ -L "$TARGET/foreign-link" ]; then
  ok "外來項目未被動到"
else
  bad "外來項目被動到"
fi

# ---- 3) 冪等 ----------------------------------------------------------------
out2="$("$ROOT/install.sh" --target "$TARGET")"
case "$out2" in
  *"新增 0"*) ok "第二次安裝冪等（新增 0）" ;;
  *) bad "第二次安裝非冪等" ;;
esac
case "$out2" in
  *"已最新"*) ok "第二次安裝回報已最新" ;;
  *) bad "第二次安裝未回報已最新" ;;
esac

# ---- 4) 清除陳舊連結 --------------------------------------------------------
ln -s "$ROOT/gone-skill" "$TARGET/gone-skill"
"$ROOT/install.sh" --target "$TARGET" >/dev/null
check_no_link "$TARGET/gone-skill" "陳舊技能連結"
check_link "$TARGET/foreign-link" "$OUTSIDE" "清除陳舊後的外來連結"

# ---- 5) 指定名稱安裝與卸載 --------------------------------------------------
T_NAMED="$BASE/skills-named"
other=""
for s in "${skills[@]}"; do
  n="${s##*/}"
  if [ "$n" != "who-is-loren" ]; then other="$n"; break; fi
done
"$ROOT/install.sh" who-is-loren --target "$T_NAMED" >/dev/null
check_link "$T_NAMED/who-is-loren" "$ROOT/who-is-loren" "指定名稱安裝 who-is-loren"
if [ -n "$other" ]; then
  check_no_link "$T_NAMED/$other" "未指定的技能 $other"
fi
"$ROOT/install.sh" --uninstall who-is-loren --target "$T_NAMED" >/dev/null
check_no_link "$T_NAMED/who-is-loren" "指定名稱卸載 who-is-loren"

# ---- 6) 衝突保護：實體目錄與外來同名連結 ------------------------------------
T_DIR="$BASE/skills-conflict-dir"
mkdir -p "$T_DIR/who-is-loren"
printf 'keep\n' > "$T_DIR/who-is-loren/keep.txt"
if "$ROOT/install.sh" who-is-loren --target "$T_DIR" >/dev/null 2>&1; then
  bad "實體目錄未被擋下"
else
  ok "實體目錄被擋下"
fi
if [ ! -L "$T_DIR/who-is-loren" ] && [ -f "$T_DIR/who-is-loren/keep.txt" ]; then
  ok "無 --force 時實體目錄內容保留"
else
  bad "無 --force 時實體目錄被改動"
fi
"$ROOT/install.sh" who-is-loren --force --target "$T_DIR" >/dev/null
check_link "$T_DIR/who-is-loren" "$ROOT/who-is-loren" "--force 後技能連結（實體目錄衝突）"
bak_dir="$(find "$T_DIR" -maxdepth 1 -name 'who-is-loren.bak-*' | head -1)"
if [ -n "$bak_dir" ] && [ -d "$bak_dir" ] && [ ! -L "$bak_dir" ] && [ -f "$bak_dir/keep.txt" ]; then
  ok "--force 備份了原實體目錄"
else
  bad "--force 未正確備份原實體目錄"
fi
"$ROOT/install.sh" --uninstall --target "$T_DIR" >/dev/null

T_LINK="$BASE/skills-conflict-link"
mkdir -p "$T_LINK"
ln -s "$OUTSIDE" "$T_LINK/who-is-loren"
if "$ROOT/install.sh" who-is-loren --target "$T_LINK" >/dev/null 2>&1; then
  bad "外來同名連結未被擋下"
else
  ok "外來同名連結被擋下"
fi
check_link "$T_LINK/who-is-loren" "$OUTSIDE" "無 --force 時外來同名連結不變"
"$ROOT/install.sh" who-is-loren --force --target "$T_LINK" >/dev/null
check_link "$T_LINK/who-is-loren" "$ROOT/who-is-loren" "--force 後技能連結（外來連結衝突）"
bak_link="$(find "$T_LINK" -maxdepth 1 -name 'who-is-loren.bak-*' | head -1)"
if [ -n "$bak_link" ] && [ -L "$bak_link" ] && [ "$(readlink "$bak_link")" = "$OUTSIDE" ]; then
  ok "--force 備份了原外來連結"
else
  bad "--force 未正確備份原外來連結"
fi
"$ROOT/install.sh" --uninstall --target "$T_LINK" >/dev/null

# ---- 7) dry-run：只預覽，不建立目標目錄 -------------------------------------
T_DRY="$BASE/skills-dry"
out_dry="$("$ROOT/install.sh" --dry-run --target "$T_DRY")"
case "$out_dry" in
  *"[預覽]"*) ok "dry-run 有預覽輸出" ;;
  *) bad "dry-run 沒有預覽輸出" ;;
esac
if [ -e "$T_DRY" ]; then bad "dry-run 建立了目標目錄"; else ok "dry-run 未建立目標目錄"; fi

# ---- 8) 全量卸載 ------------------------------------------------------------
"$ROOT/install.sh" --uninstall --target "$TARGET" >/dev/null
for s in "${skills[@]}"; do
  name="${s##*/}"
  check_no_link "$TARGET/$name" "$name"
done
if [ -d "$TARGET/foreign-copy" ]; then ok "外來複本未被動到"; else bad "外來複本被刪"; fi
check_link "$TARGET/foreign-link" "$OUTSIDE" "卸載後外來連結"
n_links=$(count_links "$TARGET")
if [ "$n_links" -eq 1 ]; then ok "卸載後目標僅剩 1 個外來連結"; else bad "卸載後連結數為 $n_links（預期 1）"; fi

if [ "$fail" -eq 0 ]; then printf 'Unix smoke 全部通過\n'; else printf 'Unix smoke 失敗\n' >&2; exit 1; fi
