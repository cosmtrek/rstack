#!/usr/bin/env bash
# 把本仓库的技能软链进 Claude Code / Codex / Antigravity（agy）的技能目录，初始化私有目录 $RSTACK_HOME，并（可选）安装 hook。
# 不覆盖已存在的同名技能：目标已存在就跳过并提示，避免冲掉你正在用的版本。
#
#   bash install.sh                # 链接技能 + 初始化 $RSTACK_HOME + 给本仓库装提交前脱敏检查
#   bash install.sh --hooks        # 同时把 Claude Code hook 合并进 ~/.claude/settings.json（会先备份）
#   bash install.sh --hooks --memory-timer  # 同时安装记忆定时单元文件
#
# 目录：claude-lead 依赖 Claude Code 主会话，只装到 Claude（$CLAUDE_SKILL_DIR，默认 ${CLAUDE_CONFIG_DIR:-~/.claude}/skills）；
# 其余技能同时装到 Codex（$CODEX_SKILL_DIR，默认 ${CODEX_HOME:-~/.codex}/skills）；
# agy 只装 AGY_SKILLS 里列的（目前是 agent-retro 和 agent-memory，$AGY_SKILL_DIR，默认 ${GEMINI_HOME:-~/.gemini}/config/skills）。
# 把某个变量设为空字符串就跳过那一边。
# 私有目录：$RSTACK_HOME（默认 ~/.rstack）下的 config/、agent-retro/、state/delegate/、state/hooks/、memory/inbox/，权限 700。
# 记忆：rstack-memory 链到 ~/.local/bin；Codex 的 config.toml 会加上 [sandbox_workspace_write] writable_roots = [inbox]（先备份，CODEX_SKILL_DIR="" 时跳过）；
# agy 的 antigravity-cli/settings.json 会加上 rstack-memory note/find 的命令放行和记忆目录读权限（AGY_SKILL_DIR="" 时跳过）。
set -euo pipefail
ROOT=$(cd "$(dirname "$0")" && pwd)
INSTALL_HOOKS=false
INSTALL_MEMORY_TIMER=false
for flag in "$@"; do
  case $flag in
    --hooks) INSTALL_HOOKS=true ;;
    --memory-timer) INSTALL_MEMORY_TIMER=true ;;
    *) echo "用法：bash install.sh [--hooks] [--memory-timer]" >&2; exit 2 ;;
  esac
done
RH=${RSTACK_HOME:-$HOME/.rstack}
unit_dir=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
# Check private paths and the new memory destinations before the installer writes.
memory_destinations=("$RH" "$HOME/.local/bin")
if $INSTALL_MEMORY_TIMER; then memory_destinations+=("$unit_dir"); fi
python3 -I - "$ROOT" "${memory_destinations[@]}" <<'PY'
import importlib.util
from pathlib import Path
import sys

helper = Path(sys.argv[1]) / "skills/agent-retro/scripts/rstack_paths.py"
spec = importlib.util.spec_from_file_location("rstack_paths", helper)
paths = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(paths)
for destination in sys.argv[2:]:
    paths.refuse_repo_out(destination, "$RSTACK_HOME 或用户配置目录")
PY
CLAUDE_DIR=${CLAUDE_SKILL_DIR-"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills"}
CODEX_DIR=${CODEX_SKILL_DIR-"${CODEX_HOME:-$HOME/.codex}/skills"}
AGY_DIR=${AGY_SKILL_DIR-"${GEMINI_HOME:-$HOME/.gemini}/config/skills"}
CLAUDE_ONLY=" claude-lead "
AGY_SKILLS=" agent-retro agent-memory "   # agy 支持矩阵见 README「支持的 harness」；新技能验证过再加进来
RETIRED=" bot-retro "   # 已从仓库移除的技能：清掉指向本仓库的旧软链

link() {  # link <目标目录> <技能源目录>
  local d=$1 s=${2%/} dst
  dst="$1/$(basename "$s")"
  if [[ -e $dst || -L $dst ]]; then
    if [[ $dst -ef $s ]]; then echo "已链接：$dst"
    else echo "跳过：$dst 已存在；要换成本仓库的版本请先自行移走"; fi
    return
  fi
  ln -s "$s" "$dst"
  echo "链接：$dst -> $s"
}

for s in "$ROOT"/skills/*/; do
  name=$(basename "$s")
  if [[ -n $AGY_DIR && $AGY_SKILLS == *" $name "* ]]; then mkdir -p "$AGY_DIR"; link "$AGY_DIR" "$s"; fi
  if [[ -n $CLAUDE_DIR ]]; then mkdir -p "$CLAUDE_DIR"; link "$CLAUDE_DIR" "$s"; fi
  [[ -n $CODEX_DIR ]] || continue
  if [[ $CLAUDE_ONLY == *" $name "* ]]; then
    # 旧版 install.sh 也链到了 Codex；只清理指向本仓库的那条软链，别的不动
    old="$CODEX_DIR/$name"
    if [[ -L $old && $old -ef ${s%/} ]]; then rm "$old"; echo "移除：$old（$name 只装到 Claude）"; fi
    continue
  fi
  mkdir -p "$CODEX_DIR"; link "$CODEX_DIR" "$s"
done

for name in $RETIRED; do
  for d in "$CLAUDE_DIR" "$CODEX_DIR" "$AGY_DIR"; do
    old="$d/$name"
    if [[ -n $d && -L $old && $(readlink "$old") == "$ROOT/skills/$name"* ]]; then rm "$old"; echo "移除：$old（$name 已从仓库移除）"; fi
  done
done

# 私有覆盖层：环境相关的配置、复盘产物、运行日志都放这里，不进仓库。
for d in "$RH" "$RH/config" "$RH/agent-retro" "$RH/state" "$RH/state/delegate" "$RH/state/hooks"; do
  mkdir -p "$d"; chmod 700 "$d"
done
echo "私有目录：$RH（config/ agent-retro/ state/delegate/ state/hooks/，权限 700）"

mkdir -p "$HOME/.local/bin"
link "$HOME/.local/bin" "$ROOT/skills/agent-memory/scripts/rstack-memory"
# 记忆 inbox：agent 用 rstack-memory note 只写这一个目录；正式记忆只由定时任务发布。
for d in "$RH/memory" "$RH/memory/inbox"; do mkdir -p "$d"; chmod 700 "$d"; done
# Codex 沙箱默认只能写工作区，把 inbox 加进全局 writable_roots，任何仓库里都能记便条。
if [[ -n $CODEX_DIR ]]; then
  python3 -I "$ROOT/skills/agent-memory/scripts/grant_inbox.py" "$RH/memory/inbox" \
    || echo "提示：没能自动给 Codex 开 inbox 写权限，Codex 里的 rstack-memory note 会失败；见上面的原因"
fi
# agy 无头和交互模式下执行命令都要授权；只放行 rstack-memory note/find 和读记忆目录。
if [[ -n $AGY_DIR ]]; then
  python3 -I "$ROOT/skills/agent-memory/scripts/grant_inbox.py" --agy "$RH/memory" \
    || echo "提示：没能自动给 agy 放行 rstack-memory，agy 里记便条会被拒绝；见上面的原因"
fi
if $INSTALL_MEMORY_TIMER; then
  # systemd 用户单元只有系统 PATH；codex 常是 node 脚本（fnm / nvm 装的），把 node 所在目录写进环境文件。
  # 沿 codex 的软链逐级找同目录有 node 的那一层，跳过 fnm 每个 shell 临时生成的目录。
  env_file=${XDG_CONFIG_HOME:-$HOME/.config}/rstack/memory.env
  if [[ ! -e $env_file ]]; then
    node_dir="" hop=$(command -v codex || true)
    while [[ -n $hop ]]; do
      dir=$(dirname "$hop")
      if [[ -x $dir/node && $dir != */fnm_multishells/* ]]; then node_dir=$dir; break; fi
      [[ -L $hop ]] || break
      next=$(readlink "$hop"); [[ $next == /* ]] || next=$dir/$next; hop=$next
    done
    if [[ -z $node_dir ]] && command -v node >/dev/null; then node_dir=$(dirname "$(readlink -f "$(command -v node)")"); fi
    mkdir -p "$(dirname "$env_file")"
    echo "PATH=$HOME/.local/bin${node_dir:+:$node_dir}:/usr/local/bin:/usr/bin:/bin" > "$env_file"
    echo "定时任务环境：$env_file（$(cat "$env_file")）"
  else
    echo "定时任务环境：$env_file 已存在，未改动"
  fi
  mkdir -p "$unit_dir"
  for unit in "$ROOT"/skills/agent-memory/systemd/*; do
    dst="$unit_dir/$(basename "$unit")"
    if [[ -e $dst || -L $dst ]]; then
      echo "跳过：$dst 已存在"
    else
      ln -s "$unit" "$dst"
      echo "安装单元：$dst"
    fi
  done
fi

# 本仓库是公开的：在自己的 clone 里装提交前脱敏检查。已有别的 pre-commit 时不覆盖，只提示。
if git -C "$ROOT" rev-parse --git-dir >/dev/null 2>&1; then
  (cd "$ROOT" && bash scripts/check_public.sh --install-hook) || true
fi

if $INSTALL_HOOKS; then
  python3 "$ROOT/hooks/install_hooks.py"
fi
echo "完成。私有配置示例：skills/agent-retro/config.example.json → $RH/config/agent-retro.json，"
echo "  skills/agent-memory/config.example.json → $RH/config/agent-memory.json，"
echo "  hooks/guard_rules.example.json → $RH/config/guard_rules.json；详见 docs/setup.md「公开与私有」。"
