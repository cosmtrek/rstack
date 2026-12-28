#!/usr/bin/env bash
# 把契约派给独立会话（codex / agy / claude）执行。必须放后台异步调用，不自己写等待循环；结束时打印 task / run 并自动记台账。
#
# 新派：dispatch.sh <workdir> <brief.md> <结论|代码> <标签>
# 续派：RESUME=<task_id | run 目录> dispatch.sh - <brief.md>     # brief 只写增量（仅 codex 会话支持续派）
# 返工开新会话：TASK=<原 task_id> dispatch.sh <workdir> <brief.md> <结论|代码> <标签>   # 记到原任务下
# 审查：REVIEW=<task_id | run 目录> dispatch.sh - [补充.md]   # 每次新开只读会话，审这个任务施工轮相对基线的累计改动
# 侦察续派成施工：STAGE=施工 RESUME=... dispatch.sh - <brief.md>   # 交付物随之改为「代码」
# 方案评审：STAGE=评审 dispatch.sh <workdir> <评审材料.md> 结论 <标签>   # 施工前评方案；默认选与当前 Lead 异构的模型族，无状态不续派
# 独立评估：STAGE=评估 dispatch.sh <workdir> <brief.md> 结论 <标签>   # 不给主管结论的第二视角；默认与评审相同的异构路由，无状态不续派
#
#   交付物「结论」：侦察、排查、盘点、评审、评估、审查；工作区出现改动会告警。支持 codex / agy / claude 后端。
#   交付物「代码」：施工。现阶段固定走 codex（workspace-write 沙箱 + RESUME 续派）。
#   配置从 $AGENT_LEAD_CONFIG（默认 $RSTACK_HOME/config/agent-lead.json）读取，格式见 config.example.json：
#     侦察 / 施工默认 codex 最新 sol（medium），审查默认 codex 最新 astra（medium）；
#     方案评审默认选异构模型族：Lead 非 agy 时走 agy（gemini-4-carbon-medium），Lead 为 agy 时自动切到 codex 最新 astra（medium）。
#     当前 Lead（lead_cli / lead_model）优先从会话环境自动识别，识别不到回退配置 lead，也可传 LEAD_CLI / LEAD_MODEL 覆盖，自动记入台账。
#     CLI=codex|agy|claude 指定后端，MODEL 写完整名或 codex 系列名（terra = 该系列最新版），MODEL=default 用后端自身配置；
#     和该环节默认路由不同的记为 model_src=override。续派、审查后的修复沿用首派的模型。
#
# 环境变量：STAGE=侦察|施工|评审|评估（不写按交付物推断：代码 → 施工，结论 → 侦察；审查只能经 REVIEW= 进入）；ORIGIN=user|me（默认 me）；
#   CLI / MODEL / EFFORT / LEAD_CLI / LEAD_MODEL / TIMEOUT（秒，默认 1800）/ ADD_DIRS="dir1 dir2" 额外可写或可读目录；
#   SERVICE_TIER（codex 服务档）；APPROVAL=user 关掉 codex auto 审批；DELEGATE_WRITABLE="dir1 dir2" 长期放行的可写目录；
#   RSTACK_HOME（默认 ~/.rstack）：台账和产物在 $RSTACK_HOME/state/delegate/；$RSTACK_HOME/config/envelope.local.md 自动接在固定约束后。
# 脚本写在 main 函数里：bash 先读完整个函数再执行，运行中改本文件不会让正在跑的派发崩溃。
set -uo pipefail
umask 077

meta_get() { sed -n "s/^$2=//p" "$1/meta"; }

# 解析私有配置、当前 Lead 身份与本轮后端模型路由。
# 第一行输出：backend<US>model<US>model_src<US>effort<US>timeout<US>lead_cli<US>lead_model
# 第二行起输出配置里的 writable_dirs（每行一个，允许路径含空格）。
resolve_config() {
  python3 -I - "$1" "${2:-}" "${3:-}" "${4:-}" <<'PY'
import glob, json, os, re, sys

stage, prev_backend, prev_model, prev_src = sys.argv[1:5]
rh = os.path.expanduser(os.environ.get("RSTACK_HOME") or "~/.rstack")
cfg_env = os.environ.get("AGENT_LEAD_CONFIG")
cfg_path = os.path.expanduser(cfg_env) if cfg_env else os.path.join(rh, "config", "agent-lead.json")
cfg = {}
if os.path.exists(cfg_path):
    try:
        cfg = json.load(open(cfg_path, encoding="utf-8"))
    except Exception as e:
        sys.exit(f"读取配置失败：{cfg_path}：{e}")
    if not isinstance(cfg, dict):
        sys.exit(f"配置应为 JSON 对象：{cfg_path}")
elif cfg_env:
    sys.exit(f"AGENT_LEAD_CONFIG 指定的配置文件不存在：{cfg_path}")

codex_cache = os.path.join(os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex"), "models_cache.json")
def latest_codex(family):
    if not family or not os.path.isfile(codex_cache):
        return ""
    try:
        data = json.load(open(codex_cache, encoding="utf-8"))
    except Exception:
        return ""
    models = data.get("models", []) if isinstance(data, dict) else data
    if any(isinstance(m, dict) and m.get("slug") == family for m in models):
        return family
    pat = re.compile(rf"^gpt-(\d+(?:\.\d+)*)-{re.escape(family)}$")
    found = []
    for m in models:
        slug = (m.get("slug") or "") if isinstance(m, dict) else ""
        hit = pat.match(slug)
        if hit and m.get("visibility", "list") == "list":
            found.append((tuple(int(p) for p in hit.group(1).split(".")), slug))
    return max(found)[1] if found else ""

def detect_live_lead():
    cid = os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or ""
    app = os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or ""
    if cid:
        model = ""
        if app:
            logs = os.path.join(app, "brain", cid, ".system_generated", "logs")
            for fn in ("transcript.jsonl", "transcript_full.jsonl"):
                p = os.path.join(logs, fn)
                if os.path.isfile(p):
                    try:
                        for line in reversed(open(p, encoding="utf-8", errors="replace").readlines()):
                            if '"PLANNER_RESPONSE"' not in line:
                                continue
                            m = json.loads(line).get("model")
                            if isinstance(m, str) and m:
                                model = m
                                break
                    except Exception:
                        pass
                    if model:
                        break
        return "agy", model
    tid = os.environ.get("CODEX_THREAD_ID") or ""
    if tid:
        model = ""
        ch = os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")
        for p in glob.glob(os.path.join(glob.escape(ch), "sessions", "**", f"*{tid}*.jsonl"), recursive=True):
            try:
                for line in reversed(open(p, encoding="utf-8", errors="replace").readlines()):
                    if '"turn_context"' not in line:
                        continue
                    m = (json.loads(line).get("payload") or {}).get("model")
                    if isinstance(m, str) and m:
                        model = m
                        break
            except Exception:
                pass
            if model:
                break
        return "codex", model
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude", ""
    return "", ""

live_cli, live_model = detect_live_lead()
lead_cfg = cfg.get("lead") if isinstance(cfg.get("lead"), dict) else {}
cfg_lead_cli = (lead_cfg.get("cli") or "").strip()
cfg_lead_model = (lead_cfg.get("model") or "").strip()
lead_cli = (os.environ.get("LEAD_CLI") or live_cli or cfg_lead_cli).strip()
if os.environ.get("LEAD_MODEL"):
    lead_model = os.environ["LEAD_MODEL"].strip()
elif live_model:
    lead_model = live_model
elif cfg_lead_model and (not lead_cli or not cfg_lead_cli or lead_cli == cfg_lead_cli):
    lead_model = cfg_lead_model
else:
    lead_model = ""

stage_key = {"侦察": "recon", "施工": "exec", "审查": "review", "评审": "design", "评估": "eval"}[stage]
builtins = {
    "recon": {"cli": "codex", "model": "sol", "effort": "medium"},
    "exec": {"cli": "codex", "model": "sol", "effort": "medium"},
    "review": {"cli": "codex", "model": "astra", "effort": "medium"},
    "design": {
        "cli": "agy",
        "model": "gemini-4-carbon-medium",
        "effort": "",
        "alt_when_same_cli_as_lead": {"cli": "codex", "model": "astra", "effort": "medium"},
    },
    # 独立评估：和方案评审一样默认换模型族，避免同族自评。
    "eval": {
        "cli": "agy",
        "model": "gemini-4-carbon-medium",
        "effort": "",
        "alt_when_same_cli_as_lead": {"cli": "codex", "model": "astra", "effort": "medium"},
    },
}
sc = dict(builtins[stage_key])
user_stages = cfg.get("stages") if isinstance(cfg.get("stages"), dict) else {}
if isinstance(user_stages.get(stage_key), dict):
    sc.update(user_stages[stage_key])

alt = sc.get("alt_when_same_cli_as_lead")
if isinstance(alt, dict) and lead_cli and lead_cli == sc.get("cli"):
    for k in ("cli", "model", "effort"):
        if k in alt:
            sc[k] = alt[k]

def infer_cli(m, fallback):
    if not m or m == "default":
        return fallback
    if latest_codex(m) or m.startswith(("gpt-", "o1-", "o3-", "o4-")):
        return "codex"
    if m.startswith("gemini-"):
        return "agy"
    if m.startswith("claude-") or m in ("opus", "sonnet", "haiku"):
        return "claude"
    return fallback

def resolve_model(cli, m):
    if not m or m == "default":
        return "default"
    if cli == "codex":
        return latest_codex(m) or m
    return m

default_cli = (sc.get("cli") or "codex").strip()
default_model = resolve_model(default_cli, (sc.get("model") or "default").strip())
default_effort = (sc.get("effort") or "").strip()

env_cli = (os.environ.get("CLI") or "").strip()
env_model = (os.environ.get("MODEL") or "").strip()
if env_cli and env_cli not in ("codex", "agy", "claude"):
    sys.exit(f"CLI 只能是 codex / agy / claude，收到「{env_cli}」")

if prev_model and not env_cli and not env_model:
    backend = prev_backend or "codex"
    model = prev_model
    model_src = prev_src or "default"
else:
    backend = env_cli or (infer_cli(env_model, default_cli) if env_model else default_cli)
    model = resolve_model(backend, env_model if env_model else default_model)
    if prev_src and not env_cli and not env_model:
        model_src = prev_src
    else:
        model_src = "default" if (backend == default_cli and model == default_model) else "override"

if os.environ.get("EFFORT"):
    effort = os.environ["EFFORT"].strip()
elif default_effort and backend == default_cli:
    effort = default_effort
else:
    effort = "model" if backend == "agy" else "medium"

timeout = str(os.environ.get("TIMEOUT") or cfg.get("timeout") or 1800)
if not timeout.isdigit() or int(timeout) <= 0:
    sys.exit(f"TIMEOUT 应为正整数秒，收到「{timeout}」")

out_model = "" if model == "default" else model
print("\x1f".join([backend, out_model, model_src, effort, timeout, lead_cli, lead_model]))
wdirs = cfg.get("writable_dirs") or []
if isinstance(wdirs, list):
    for d in wdirs:
        if isinstance(d, str) and d.strip():
            print(os.path.expanduser(os.path.expandvars(d.strip())))
PY
}

# agy / claude 无头 JSON 输出提取：回复写进 final.md，打印「会话 id<US>告警」。
# 分隔符用 \x1f 不用 \t：\t 是 IFS 空白，会话 id 为空时 read 会吞掉行首空字段，告警错位成会话 id。
headless_extract() {
  python3 -I - "$1" "$2" "$3" <<'PY'
import json, sys
backend, src, dst = sys.argv[1:4]
text = open(src, errors="replace").read().strip()
key = "response" if backend == "agy" else "result"
d = None
try:
    cand = json.loads(text)
    if isinstance(cand, dict):
        d = cand
    elif isinstance(cand, list):
        for item in reversed(cand):
            if isinstance(item, dict) and (d is None or key in item):
                d = item
                if key in item:
                    break
except ValueError:
    for line in reversed(text.splitlines()):
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if isinstance(o, dict) and (d is None or key in o):
            d = o
            if key in o:
                break
if d is None:
    open(dst, "w").close()
    print(f"\x1f{backend} 输出不是合法 JSON（见 events.jsonl / stderr.log）")
    sys.exit()
resp = d.get(key) or ""
if not isinstance(resp, str):
    resp = json.dumps(resp, ensure_ascii=False)
with open(dst, "w") as f:
    f.write(resp)
warn = []
if backend == "agy":
    if d.get("status") != "SUCCESS":
        warn.append(f"agy 状态 {d.get('status')}")
    if d.get("denied_actions"):
        warn.append("被拒的工具调用：" + "、".join(a.get("display_name") or a.get("action") or "?" for a in d["denied_actions"]))
    sid = d.get("conversation_id") or ""
else:
    if d.get("is_error") or (d.get("subtype") and d.get("subtype") != "success"):
        warn.append(f"claude 状态 {d.get('subtype') or 'error'}")
    sid = d.get("session_id") or ""
if not resp.strip():
    warn.append(f"{backend} 没有产出回复正文")
print(f"{sid}\x1f{'；'.join(warn)}")
PY
}

# 某任务的全部 run 目录，按时间排序；第二个参数非空时去掉审查轮和评审轮（续派接的是侦察 / 施工会话）。
task_runs() {
  local m
  # 按目录名排序（先去掉 /meta）：否则「x-r3/meta」会排在「x/meta」前面。
  grep -Flx -- "task=$1" "$RUNS"/*/meta 2>/dev/null | sed 's#/meta$##' | sort | while read -r m; do
    [[ -n ${2:-} ]] && grep -Fqx -e 'stage=审查' -e 'stage=评审' -e 'stage=评估' "$m/meta" && continue
    echo "$m"
  done
}

add_cache_dir() {
  local dir=${1:-} existing
  [[ -n $dir && -d $dir ]] || return 0
  for existing in ${caches[@]+"${caches[@]}"}; do
    [[ $existing == "$dir" ]] && return 0
  done
  caches+=("$dir")
}

main() {
  if [[ ${RSTACK_DISPATCHED:-} == 1 ]]; then
    echo "拒绝递归派发：当前已在 dispatch 子会话内（RSTACK_DISPATCHED=1），执行者只按契约完成任务或停下汇报。" >&2
    return 2
  fi
  local DG; DG=$(cd "$(dirname "$0")" && pwd)
  local timeout_cmd dep
  timeout_cmd=$(command -v timeout || command -v gtimeout) || {
    echo "缺少 timeout：macOS 请运行 brew install coreutils，Linux 请安装 coreutils。" >&2
    return 127
  }
  for dep in git python3; do
    command -v "$dep" >/dev/null || { echo "缺少命令：${dep}，请先安装并确认它在 PATH 里。" >&2; return 127; }
  done
  # 运行状态（台账、每次派发的产物）统一放 $RSTACK_HOME/state/delegate/，不进仓库。
  local STATE="${RSTACK_HOME:-$HOME/.rstack}/state/delegate"; local RUNS="$STATE/runs"
  local LOCAL_ENVELOPE="${RSTACK_HOME:-$HOME/.rstack}/config/envelope.local.md"
  local wd brief deliver label task thread="" prev="" review_base=""
  local prev_backend="" prev_model="" prev_src=""
  local builds=() b
  # codex 沙箱默认只读家目录。纯构建 / 包缓存、fnm 软链目录只读时会失败或逼得子会话在 run 目录里反复重建副本；
  # 仅放行已存在的无凭证缓存目录（不替你创建），私有目录和登录态仍由 DELEGATE_WRITABLE / writable_dirs 显式放行。
  local caches=() c
  local xdg_cache="${XDG_CACHE_HOME:-$HOME/.cache}"
  local xdg_data="${XDG_DATA_HOME:-$HOME/.local/share}"
  local xdg_state="${XDG_STATE_HOME:-$HOME/.local/state}"
  local default_caches=(
    "$xdg_cache/go-build"
    "$xdg_cache/golangci-lint"
    "$xdg_cache/uv"
    "$xdg_cache/pip"
    "$xdg_cache/pnpm"
    "$xdg_data/pnpm/store"
    "$HOME/.npm"
    "$xdg_cache/node"
    "$xdg_cache/pre-commit"
    # fnm 每个 shell 在这里建 node 软链，只读时 node / npm 脚本直接失败（实测）。
    "$xdg_state/fnm_multishells"
  )
  for c in "${default_caches[@]}" ${DELEGATE_WRITABLE:-}; do
    add_cache_dir "$c"
  done
  mkdir -p "$STATE" "$RUNS" || return 1

  if [[ -n ${RESUME:-} ]]; then
    brief=${2:?续派用法: RESUME=<task_id|run目录> dispatch.sh - <brief.md>}
    # 找到这个任务最近一次派发：接受 task_id 或 run 目录（路径 / 目录名）。
    if [[ -d $RESUME ]]; then prev=$(cd "$RESUME" && pwd)
    elif [[ -d $RUNS/$RESUME ]]; then prev="$RUNS/$RESUME"
    else
      # 跳过没拿到 codex 会话 id 的轮次（启动即崩或无状态后端），续派接最近一个有效的 codex 施工 / 侦察会话。
      prev=$(task_runs "$RESUME" skip-review | while read -r b; do
        local pb; pb=$(meta_get "$b" backend)
        [[ ${pb:-codex} == codex ]] && grep -q '^thread=.' "$b/meta" && echo "$b"
      done | tail -1)
    fi
    [[ -n $prev && -f $prev/meta ]] || { echo "续派失败：找不到可续派的 codex 任务或 run「${RESUME}」（无状态后端请用 TASK=<task_id> 新派）" >&2; exit 2; }
    [[ $(meta_get "$prev" stage) == 审查 ]] && { echo "审查会话不续派：拿不准的意见自己读代码核实，要重审就再派 REVIEW" >&2; exit 2; }
    [[ $(meta_get "$prev" stage) == 评审 ]] && { echo "评审会话不续派：拿不准的意见自己核实，方案改了要再评就重新派 STAGE=评审" >&2; exit 2; }
    [[ $(meta_get "$prev" stage) == 评估 ]] && { echo "评估会话不续派：要补材料就用 TASK=$(meta_get "$prev" task) STAGE=评估 新派" >&2; exit 2; }
    prev_backend=$(meta_get "$prev" backend); prev_backend=${prev_backend:-codex}
    [[ $prev_backend == codex ]] || { echo "续派失败：$prev 的后端是 ${prev_backend}（无状态），仅 codex 会话支持 RESUME，请用 TASK=$(meta_get "$prev" task) 新派" >&2; exit 2; }
    # 上一轮没记评定就不续派：首轮停下的轮次最容易漏记，而它们正是契约缺口的主要样本。
    [[ -n ${ALLOW_UNSCORED:-} ]] || python3 -I "$DG/ledger.py" scored "$prev" || exit 2
    thread=$(sed -n 's/^thread=//p' "$prev/meta")
    [[ $thread =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] \
      || { echo "续派失败：$prev 里没有合法的 codex 会话 id（thread=${thread}），不能续派，请新派" >&2; exit 2; }
    task=$(sed -n 's/^task=//p' "$prev/meta"); wd=$(sed -n 's/^workdir=//p' "$prev/meta")
    deliver=$(sed -n 's/^deliver=//p' "$prev/meta"); label=$(sed -n 's/^label=//p' "$prev/meta")
    STAGE=${STAGE:-$(sed -n 's/^stage=//p' "$prev/meta")}; ORIGIN=${ORIGIN:-$(sed -n 's/^origin=//p' "$prev/meta")}
    [[ $STAGE == 施工 ]] && deliver=代码  # 侦察会话续派施工
    prev_model=$(meta_get "$prev" model); prev_src=$(meta_get "$prev" model_src)
  elif [[ -n ${REVIEW:-} ]]; then
    brief=${2:-/dev/null}
    if [[ -d $REVIEW ]]; then task=$(meta_get "$(cd "$REVIEW" && pwd)" task)
    elif [[ -d $RUNS/$REVIEW ]]; then task=$(meta_get "$RUNS/$REVIEW" task)
    else task=$REVIEW; fi
    while read -r b; do [[ -n $b && $(meta_get "$b" deliver) == 代码 ]] && builds+=("$b"); done < <(task_runs "$task" skip-review)
    (( ${#builds[@]} )) || { echo "审查失败：任务「${task}」没有交付物为代码的派发，无从审查" >&2; exit 2; }
    # 以最后一个施工轮的工作目录为准（TASK= 返工可能换了 worktree），基线取同一目录里最早的施工轮。
    wd=$(meta_get "${builds[${#builds[@]}-1]}" workdir); label=$(meta_get "${builds[${#builds[@]}-1]}" label)
    for b in "${builds[@]}"; do [[ $(meta_get "$b" workdir) == "$wd" ]] && { review_base=$b; break; }; done
    [[ -f $review_base/base.head ]] || { echo "审查失败：${review_base} 没有基线（工作目录不是 git 仓库？）" >&2; exit 2; }
    deliver=结论; STAGE=审查
  else
    wd=$(cd "${1:?用法: dispatch.sh <workdir> <brief.md> <结论|代码> <标签>}" && pwd -P) || return 2
    brief=${2:?缺 brief}; deliver=${3:?缺交付物（结论|代码）}; label=${4:?缺标签}
    task=${TASK:-"$(date +%Y%m%d)-$label"}  # 带年份：跨年同一天同标签不撞名
    if [[ -n ${TASK:-} ]] && ! grep -Fqx -- "task=$TASK" "$RUNS"/*/meta 2>/dev/null; then
      echo "TASK=$TASK 没有派发记录，返工要沿用已有任务的 task_id" >&2; exit 2
    fi
    if [[ -n ${TASK:-} && -z ${ALLOW_UNSCORED:-} ]]; then
      local last
      if [[ ${STAGE:-} == 评估 ]]; then last=$(task_runs "$TASK" | tail -1)
      else last=$(task_runs "$TASK" skip-review | tail -1); fi
      [[ -z $last ]] || python3 -I "$DG/ledger.py" scored "$last" || exit 2
    fi
    # 新派撞上已有 task_id（同一天同标签）会把两个任务并成一个：台账混在一起，RESUME / REVIEW 也可能接到另一个任务的会话。
    if [[ -z ${TASK:-} ]]; then
      local dup; dup=$(grep -Flx -- "task=$task" "$RUNS"/*/meta 2>/dev/null | sed 's#/meta$##' | sort)
      if [[ -n $dup ]]; then
        printf '派发拒绝：task_id「%s」已存在：\n%s\n返工或同一任务的后续轮次用 TASK=%s（新会话）或 RESUME=%s（续派）；不相干的新任务换个标签。\n' \
          "$task" "$(sed 's/^/  - /' <<<"$dup")" "$task" "$task" >&2
        exit 2
      fi
    fi
  fi
  [[ -f $brief || $brief == /dev/null ]] || { echo "brief 不存在: $brief" >&2; exit 2; }
  # worktree 的 git 元数据在主仓 .git/worktrees/<名> 下、不在工作区里：git add / status 写 index.lock 会报只读（实测），
  # git write-tree / 远端检查打包树对象时还会写主仓共享对象库 .git/objects；只放行本 worktree 的 gitdir 与共享 objects，不放行整个主仓 .git。
  local gd; gd=$(git -C "$wd" rev-parse --absolute-git-dir 2>/dev/null || true)
  [[ -n $gd && $gd != "$wd"/* ]] && add_cache_dir "$gd"
  local gcd; gcd=$(git -C "$wd" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)
  [[ -n $gcd && $gcd != "$gd" && $gcd != "$wd"/* && -d $gcd/objects ]] && add_cache_dir "$gcd/objects"
  # 产物目录由本脚本固定（见下方 prompt「不写 /tmp」）；施工 brief 指定 /tmp 写入位置会与约束冲突；
  # 只读交付（结论：侦察 / 评审 / 审查 / 评估）不改文件，常在背景里叙述历史写入 /tmp 的事实，不拦截。
  local tmpw=""
  [[ $deliver == 代码 ]] && tmpw=$(grep -nE '/tmp/' "$brief" | grep -E '写|放|存|输出|产物|临时' | grep -vE '(取消|不写|不放|不要|别写|别放|只读)[^，。；;,]{0,8}/tmp/' || true)
  [[ -n $tmpw ]] && { printf '派发拒绝：brief 指定了 /tmp 作为写入位置，和固定约束「产物一律写本次 run 目录」冲突：\n%s\n删掉这几行即可，产物目录会自动写进 prompt；只是读取 /tmp 下的输入文件不受影响。\n' "$tmpw" >&2; exit 2; }
  case $deliver in 结论|代码) ;; *) echo "交付物只能是 结论 或 代码" >&2; exit 2 ;; esac
  if [[ -z $label || $label == */* || $label == *$'\n'* ]]; then
    echo "标签不能为空，也不能包含斜杠或换行。" >&2
    return 2
  fi
  local stage=${STAGE:-}; [[ -z $stage ]] && { [[ $deliver == 代码 ]] && stage=施工 || stage=侦察; }
  # 只认这几个值：写错的 STAGE 会被当成新环节照常派出去，既不走对应逻辑，台账也多出一个怪分组。
  case $stage in
    侦察|施工|评审|评估) ;;
    审查) [[ -n $review_base ]] || { echo "审查只能经 REVIEW=<task_id> 派发，不能手写 STAGE=审查" >&2; exit 2; } ;;
    *) echo "STAGE 只能是 侦察 / 施工 / 评审 / 评估（审查经 REVIEW= 派发），收到「${stage}」" >&2; exit 2 ;;
  esac
  if [[ $stage == 施工 && $deliver != 代码 ]]; then
    echo "施工的交付物只能是 代码" >&2; exit 2
  elif [[ $stage == 侦察 && $deliver != 结论 ]]; then
    echo "侦察的交付物只能是 结论" >&2; exit 2
  elif [[ $stage == 评审 ]]; then
    [[ -n $prev || -n ${TASK:-} ]] && { echo "评审须独立派发，方案改了就重新派 STAGE=评审" >&2; exit 2; }
    [[ $deliver == 结论 ]] || { echo "评审的交付物只能是 结论" >&2; exit 2; }
  elif [[ $stage == 评估 ]]; then
    [[ -n $prev ]] && { echo "评估不续派，补材料用 TASK=<task_id> STAGE=评估 新派" >&2; exit 2; }
    [[ $deliver == 结论 ]] || { echo "评估的交付物只能是 结论" >&2; exit 2; }
  fi
  local origin=${ORIGIN:-me}
  local resolved backend model model_src effort to lead_cli lead_model cfg_dir
  resolved=$(resolve_config "$stage" "$prev_backend" "$prev_model" "$prev_src") || exit 2
  {
    IFS=$'\x1f' read -r backend model model_src effort to lead_cli lead_model
    while IFS= read -r cfg_dir; do
      add_cache_dir "$cfg_dir"
    done
  } <<< "$resolved"
  if [[ $deliver == 代码 && $backend != codex ]]; then
    echo "派发拒绝：施工（交付物=代码）现阶段只支持 codex 后端（需 workspace-write 沙箱与 RESUME 续派）；收到 CLI=${backend}。" >&2
    exit 2
  fi
  if [[ -n $prev && $backend != codex ]]; then
    echo "续派失败：RESUME 仅支持 codex 会话，收到 CLI=${backend}。" >&2
    exit 2
  fi
  if ! command -v "$backend" >/dev/null; then
    echo "缺少命令：${backend}，请先安装并登录，确认它在 PATH 里。" >&2
    [[ $backend == agy ]] && echo "没有 agy 时可用 CLI=codex MODEL=astra（或在 agent-lead.json 配置 stages.design / stages.eval）走 codex 会话。" >&2
    return 127
  fi

  local base="$RUNS/$(date +%Y%m%d-%H%M%S)-$backend-$label"
  [[ $stage == 审查 ]] && base+=-review; [[ $stage == 评审 ]] && base+=-design; [[ $stage == 评估 ]] && base+=-eval
  local rounds; rounds=$(grep -Flx -- "task=$task" "$RUNS"/*/meta 2>/dev/null | wc -l)
  local run="$base"
  while :; do
    (( rounds > 0 )) && run="$base-r$(( rounds + 1 ))"
    if mkdir "$run" 2>/dev/null; then break; fi
    [[ -d $run ]] || { echo "无法创建产物目录：$run" >&2; return 1; }
    (( rounds += 1 ))
  done
  cp "$brief" "$run/brief.md" || return 1

  # 基线：不提交，靠 HEAD + status + diff 记录派发前状态，复核和回滚都以它为准。
  local branch="" head="" st=""
  if git -C "$wd" rev-parse --verify -q HEAD >/dev/null 2>&1; then
    git -C "$wd" rev-parse HEAD > "$run/base.head"
    git -C "$wd" status --porcelain -uall > "$run/base.status"
    git -C "$wd" diff HEAD > "$run/base.diff"
    branch=$(git -C "$wd" branch --show-current); head=$(git -C "$wd" log -1 --format='%h %s')
    st=$(git -C "$wd" status --short | head -30)
  fi

  # 信封：派发时刻的工作区快照 + 我写的契约 + 固定约束与汇报格式。
  {
    if [[ -n $review_base ]]; then
      echo "# 审查任务 ${task}"
    elif [[ $stage == 评审 ]]; then
      echo "# 方案评审任务 ${task}"
    elif [[ -n $prev ]]; then
      echo "# 续派（任务 ${task}）"; echo
      echo "下面是自上次以来的变化或返工意见；原任务契约与约束仍然有效。"
    else
      echo "# 任务 ${task}（交付物：$deliver · 阶段：${stage}）"
    fi
    echo
    echo "## 派发时的工作区快照（脚本自动采集，以此为准）"; echo
    echo "- 工作目录：$wd"
    [[ -n $branch$head ]] && echo "- 分支：${branch:-（游离 HEAD）}；HEAD：$head"
    if [[ -n $st ]]; then echo "- 未提交改动："; echo '```'; echo "$st"; echo '```'; else echo "- 工作区干净"; fi
    [[ -z $review_base && $stage != 评审 ]] && echo "- 本次产物目录：${run}（中间结果、报告、脚本一律写在这里，不写 /tmp）"
    echo; echo "---"; echo
    if [[ -n $review_base ]]; then
      echo "## 审查对象"; echo
      echo "- 基线提交：$(cat "$review_base/base.head")。用 \`git diff $(cut -c1-12 "$review_base/base.head")\` 看已跟踪文件的改动；"
      echo "  未跟踪的新文件用 \`git status --porcelain -uall\` 对照 $review_base/base.status 找出。"
      if [[ -s $review_base/base.status ]]; then
        echo "- **注意：派发前工作区就有未提交改动**，\`git diff\` 会把它们和本任务改动混在一起。下列文件要先减去"
        echo "  $review_base/base.diff 里的旧改动再审，旧改动本身不审："
        sed 's/^/  - /' "$review_base/base.status"
      fi
      echo "- 施工轮产物目录（执行者汇报 final.md、测试日志）：先独立审完改动，再读它们核对执行者自称的验证。"
      for b in "${builds[@]}"; do echo "  - $b"; done
      echo; echo "## 契约（主会话写给执行者的原文，按派发顺序；第一份是原契约，后面是续派增量）"
      for b in "${builds[@]}"; do echo; echo "### $(basename "$b")"; echo; cat "$b/brief.md"; done
      if [[ -s $brief ]]; then echo; echo "## 本次审查的补充说明"; echo; cat "$brief"; fi
      echo; echo "---"; echo
      cat "$DG/../references/review.md"
      [[ -f $LOCAL_ENVELOPE ]] && { echo; echo "## 仓库红线（按此审查，执行者也受它约束）"; echo; cat "$LOCAL_ENVELOPE"; }
    elif [[ $stage == 评审 ]]; then
      echo "## 评审材料（主会话提供：目标、方案、已拍板的约束）"; echo
      cat "$brief"
      echo; echo "---"; echo
      cat "$DG/../references/design-review.md"
      [[ -f $LOCAL_ENVELOPE ]] && { echo; echo "## 仓库红线（方案也要守，执行者受它约束）"; echo; cat "$LOCAL_ENVELOPE"; }
    else
      cat "$brief"
    fi
    if [[ $stage == 评估 ]]; then
      echo; echo "---"; echo
      cat <<'EVAL'
## Fixed Independent Evaluation Constraints (Appended by the Script)

- Build your own assessment strictly from the raw request, verified facts in this brief, and read-only repository inspection. Draw your own conclusions independently of any prior draft and make assumptions explicit.
- Label each substantive claim as **observed** (cite file:line or command evidence), **inferred** (identify the observations it follows from), or **speculative** (state how to verify the hypothesis).
EVAL
      if [[ $backend != codex ]]; then
        echo; echo "### Executor Supplement (${backend})"; echo
        echo "- Follow this brief and the fixed constraints below. Keep the repository read-only and perform no external writes."
        if [[ $backend == claude ]]; then
          echo "- File-editing tools are disabled in this session. Put the complete report in your final reply (saved verbatim as final.md)."
        else
          echo "- Save intermediate files only in the run artifact directory listed above. Put the complete report in your final reply (saved verbatim as final.md)."
        fi
      fi
    fi
    if [[ -z $prev && -z $review_base && $stage != 评审 ]]; then
      echo; echo "---"; echo
      cat "$DG/../references/envelope.md"
      # 个人环境特有的红线写在私有覆盖层，存在就接在通用约束后面；不写进仓库里的 envelope.md。
      [[ -f $LOCAL_ENVELOPE ]] && { echo; cat "$LOCAL_ENVELOPE"; }
      echo
      if [[ $deliver == 代码 ]]; then cat "$DG/../references/report-code.md"; else cat "$DG/../references/report-result.md"; fi
    elif [[ -n $prev && $deliver == 代码 ]]; then
      echo; echo "---"; echo
      echo "## Fixed Resumption Constraints (Appended by the Script)"; echo
      echo "- Prefer reusing existing boundaries or deleting redundant paths. If the fix requires introducing persistent state, concurrency locks, version fields, or compatibility layers that expand behavioral, persistence, or compatibility commitments beyond the incremental contract, stop and report the design trade-off first."
    fi
  } > "$run/prompt.md"

  local net=true cmd stdin_file="$run/prompt.md"
  if [[ $backend == agy ]]; then
    # 权限用 agy 默认的自动审核；--mode plan 不保证只读（实测照样写文件），headless 下还会停在等计划确认。
    # prompt 走参数：单个参数有长度上限，材料长时改为让它读 run 目录里的 prompt.md。stdin 给 /dev/null，免得被当成追加输入。
    local agy_prompt agy_head
    cmd=(agy --output-format json --print-timeout "${to}s")
    [[ -n $model ]] && cmd+=(--model "$model")
    [[ -n $effort && $effort != model ]] && cmd+=(--effort "$effort")
    [[ $stage == 侦察 || $stage == 评估 ]] && cmd+=(--add-dir "$run")
    local d; for d in ${ADD_DIRS:-}; do cmd+=(--add-dir "$d"); done
    if (( $(wc -c < "$run/prompt.md") < 100000 )); then
      agy_prompt=$(cat "$run/prompt.md")
    else
      [[ $stage != 侦察 && $stage != 评估 ]] && cmd+=(--add-dir "$run")
      if [[ $stage == 评审 ]]; then agy_head="# 方案评审任务 ${task}"
      elif [[ $stage == 审查 ]]; then agy_head="# 审查任务 ${task}"
      else agy_head="# 任务 ${task}（交付物：$deliver · 阶段：${stage}）"; fi
      agy_prompt="${agy_head}

本次任务的完整材料和要求在 $run/prompt.md，文件较长：先分段读到末尾，再按其中的要求执行。你的最后一条回复就是完整报告。"
    fi
    cmd+=(-p "$agy_prompt"); stdin_file=/dev/null
    to=$(( to + 60 ))  # 让 agy 自己的 --print-timeout 先到点，交回部分结果和 AGY_ERROR
  elif [[ $backend == claude ]]; then
    # 只读无状态调用（侦察 / 审查 / 评审）：禁写文件工具并拒批权限弹窗，避免无头卡住或改坏工作区。
    cmd=(claude -p --output-format json --permission-mode dontAsk --permission-prompts none
         --disallowedTools "Edit Write MultiEdit NotebookEdit")
    [[ -n $model ]] && cmd+=(--model "$model")
    [[ -n $effort && $effort != model ]] && cmd+=(--effort "$effort")
    [[ $stage == 侦察 || $stage == 评估 ]] && cmd+=(--add-dir "$run")
    local d; for d in ${ADD_DIRS:-}; do cmd+=(--add-dir "$d"); done
  else
    cmd=(codex exec --skip-git-repo-check -c "model_reasoning_effort=\"$effort\""
         -c "approvals_reviewer=\"${APPROVAL:-auto_review}\"" -c "sandbox_workspace_write.network_access=$net")
    [[ -n $model ]] && cmd+=(-m "$model")
    [[ -n ${SERVICE_TIER:-} ]] && cmd+=(-c "service_tier=\"$SERVICE_TIER\"")
    if [[ -n $prev ]]; then
      # resume 不接受 -s / -C / --add-dir，也不沿用首派的放行（实测）：用 -c 显式给沙箱和可写目录，并在工作区里启动。
      local roots="\"$wd\",\"$RUNS\"" c d
      for c in ${caches[@]+"${caches[@]}"} ${ADD_DIRS:-}; do roots+=",\"$c\""; done
      cmd=(codex exec resume "${cmd[@]:2}" -c 'sandbox_mode="workspace-write"'
           -c "sandbox_workspace_write.writable_roots=[$roots]" --json -o "$run/final.md" "$thread" -)
    elif [[ $stage == 审查 || $stage == 评审 ]]; then
      # 只读且不审批越界请求：auto 审批可能放行写操作，审查者不该有任何写入。报告由 codex 自己经 -o 落盘。
      cmd+=(-s read-only -c 'approval_policy="never"' -C "$wd" --json -o "$run/final.md" -)
    else
      # 首派只需写本次 run 目录；放行整个 runs/ 是保守做法。续派不靠这里的放行：resume 不沿用首派放行，由上面的 writable_roots 显式给出。
      cmd+=(-s workspace-write -C "$wd" --add-dir "$RUNS")
      local c; for c in ${caches[@]+"${caches[@]}"}; do cmd+=(--add-dir "$c"); done
      local d; for d in ${ADD_DIRS:-}; do cmd+=(--add-dir "$d"); done
      cmd+=(--json -o "$run/final.md" -)
    fi
  fi

  local start rc attempt; start=$(date +%s)
  for attempt in 1 2; do
    (cd "$wd" && RSTACK_DISPATCHED=1 "$timeout_cmd" "$to" "${cmd[@]}") < "$stdin_file" > "$run/events.jsonl" 2> "$run/stderr.log"
    rc=$?
    # 模型容量报错（很快退出、无产出）自动重试一次；agy / claude 的 stdout 含整份回复，可能引用到这些字样，只查 stderr。
    local retry_src=("$run/stderr.log"); [[ $backend == codex ]] && retry_src+=("$run/events.jsonl")
    if [[ $rc -ne 0 && $attempt -eq 1 ]] && grep -qiE 'capacity|overloaded|"retryable": ?true' "${retry_src[@]}" 2>/dev/null; then
      echo "容量报错，30 秒后重试一次" >&2; sleep 30; continue
    fi
    break
  done
  local secs=$(( $(date +%s) - start ))

  local diffstat="" warn=""
  if [[ -f $run/base.head ]]; then
    git -C "$wd" diff "$(cat "$run/base.head")" > "$run/after.diff"
    git -C "$wd" status --porcelain -uall > "$run/after.status"
    local head_now; head_now=$(git -C "$wd" rev-parse HEAD)
    [[ $head_now != "$(cat "$run/base.head")" ]] && warn="执行期间 HEAD 从 $(cut -c1-12 "$run/base.head") 变成 ${head_now:0:12}（有人提交或切了分支）" && echo "警告：$warn" >&2
    if ! cmp -s "$run/base.status" "$run/after.status" || ! git -C "$wd" diff HEAD | cmp -s - "$run/base.diff" || [[ -n $warn ]]; then
      diffstat=$(git -C "$wd" diff --shortstat "$(cat "$run/base.head")" | sed 's/^ *//')
      [[ -z $diffstat ]] && diffstat="工作区有变化（见 after.status）"
      [[ $deliver == 结论 ]] && warn="${warn:+${warn}；}交付物是结论却改动了工作区（${diffstat}）" && echo "警告：交付物是结论却改动了工作区" >&2
    fi
  fi

  local new_thread hwarn=""
  if [[ $backend == agy || $backend == claude ]]; then
    IFS=$'\x1f' read -r new_thread hwarn < <(headless_extract "$backend" "$run/events.jsonl" "$run/final.md")
    if [[ -n $hwarn ]]; then
      warn="${warn:+${warn}；}$hwarn"; echo "警告：$hwarn" >&2
      [[ $rc -eq 0 && ! -s $run/final.md ]] && rc=1  # 退出码 0 却没有报告，按失败处理
    fi
  else
    new_thread=$(grep -m1 -o '"thread_id":"[^"]*"' "$run/events.jsonl" 2>/dev/null | cut -d'"' -f4)
  fi
  [[ -n $prev && -n $new_thread && $new_thread != "$thread" ]] && warn="${warn:+${warn}；}续派开了新会话 ${new_thread}（原 ${thread}）" && echo "警告：续派没接上原会话" >&2
  cat > "$run/meta" <<EOF
task=$task
stage=$stage
deliver=$deliver
origin=$origin
lead_cli=$lead_cli
lead_model=$lead_model
backend=$backend
model=${model:-default}
model_src=$model_src
effort=$effort
approval=$([[ $backend == agy ]] && echo agy_default || ([[ $backend == claude ]] && echo dontAsk || echo "${APPROVAL:-auto_review}"))
tier=${SERVICE_TIER:-default}
workdir=$wd
label=$label
exit=$rc
secs=$secs
thread=${new_thread:-$thread}
resume_of=${prev:+$(basename "$prev")}
diffstat=$diffstat
warn=$warn
EOF
  python3 -I "$DG/ledger.py" auto "$run" || echo "台账自动记录失败（不影响产物）" >&2
  echo "task=$task exit=$rc secs=$secs run=$run"
  echo "复核后记评定（输出不要重定向，失败会报错）：$(python3 -I "$DG/ledger.py" note-cmd "$run" 2>/dev/null)"
  if (( rc != 0 )); then
    echo "派发失败（退出码 ${rc}），详见 $run/stderr.log" >&2
  fi
  return "$rc"
}

main "$@"; exit $?
