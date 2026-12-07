#!/usr/bin/env bash
# 把契约派给 codex 执行。必须用 Bash run_in_background 调用，不自己写等待循环；结束时打印 task / run 并自动记台账。
#
# 新派：dispatch.sh <workdir> <brief.md> <结论|代码> <标签>
# 续派：RESUME=<task_id | run 目录> dispatch.sh - <brief.md>     # brief 只写增量（变了什么 / 返工意见）
# 返工开新会话：TASK=<原 task_id> dispatch.sh <workdir> <brief.md> <结论|代码> <标签>   # 记到原任务下
# 审查：REVIEW=<task_id | run 目录> dispatch.sh - [补充.md]   # 每次新开只读会话，审这个任务施工轮相对基线的累计改动
# 侦察续派成施工：STAGE=施工 RESUME=... dispatch.sh - <brief.md>   # 交付物随之改为「代码」
# 方案评审：STAGE=评审 dispatch.sh <workdir> <评审材料.md> 结论 <标签>   # 施工前评方案；默认 agy 的 Gemini，无状态不续派
#
#   交付物「结论」：侦察、排查、盘点、跑测试；工作区出现改动会告警。
#   交付物「代码」：施工。
#   模型默认用 codex 模型缓存里最新的 sol 系列（DELEGATE_MODEL_FAMILY 可换系列），审查默认最新的 astra 系列
#   （REVIEW_MODEL_FAMILY 可换），推理强度默认 medium。MODEL 可写完整名（gpt-6.2-sol）或系列名（terra = 该系列最新版），
#   MODEL=default 回到 codex 自己的配置；和该环节默认模型不同的记为 model_src=override，台账据此把试模型的轮次分开。
#   续派、审查后的修复沿用首派的模型。
#   权限：施工 / 侦察是可写工作区 + 联网 + auto 审批（越出沙箱的请求由 codex 自动审核），对外写操作靠信封红线约束；
#   审查是只读沙箱、不审批越界请求（approval_policy=never）。
#   评审默认交给 agy（DESIGN_REVIEW_MODEL，默认 gemini-4-carbon-medium），权限用 agy 默认的自动审核；只读靠评审约束，
#   派发后照常比对工作区，有改动就告警。MODEL 写 codex 模型（如 astra）时评审改走 codex 只读会话，便于配对比较。
#
# 环境变量：STAGE=侦察|施工|评审（不写按交付物推断：代码 → 施工，结论 → 侦察；审查只能经 REVIEW= 进入，其他值直接报错）；ORIGIN=user|me（用户点名派发填 user，默认 me）；
#   MODEL / EFFORT（默认 medium）/ TIMEOUT（秒，默认 1800）/ ADD_DIRS="dir1 dir2" 额外可写目录；
#   SERVICE_TIER（不设就用 codex 默认档）；APPROVAL=user 关掉 auto 审批。
#   DELEGATE_WRITABLE="dir1 dir2"：长期放行的可写目录（CLI 登录态、构建缓存等），建议写进 shell 配置。
#   RSTACK_HOME（默认 ~/.rstack）：台账和产物在 $RSTACK_HOME/state/delegate/；
#   $RSTACK_HOME/config/envelope.local.md 存在时自动接在固定约束后面（个人环境的红线放这里，不进仓库）。
# 脚本写在 main 函数里：bash 先读完整个函数再执行，运行中改本文件不会让正在跑的派发崩溃。
set -uo pipefail
umask 077

# 参数是缓存里的完整模型名就原样返回；否则当系列名，返回该系列版本号最大、列表可见的模型（例如 gpt-6.2-sol）。
# 没有缓存或找不到就返回空。
latest_model() {
  python3 -I - "$1" "${CODEX_HOME:-$HOME/.codex}/models_cache.json" <<'PY' 2>/dev/null
import json, re, sys
family, path = sys.argv[1], sys.argv[2]
data = json.load(open(path))
models = data.get("models", []) if isinstance(data, dict) else data
if any(model.get("slug") == family for model in models):
    print(family)
    sys.exit()
pattern = re.compile(rf"^gpt-(\d+(?:\.\d+)*)-{re.escape(family)}$")
found = []
for model in models:
    slug = model.get("slug") or ""
    match = pattern.match(slug)
    if match and model.get("visibility", "list") == "list":
        found.append((tuple(int(part) for part in match.group(1).split(".")), slug))
if found:
    print(max(found)[1])
PY
}

meta_get() { sed -n "s/^$2=//p" "$1/meta"; }

# agy -p --output-format json 的结果：回复写进 final.md，打印「会话 id<US>告警」。
# 分隔符用 \x1f 不用 \t：\t 是 IFS 空白，会话 id 为空时 read 会吞掉行首空字段，告警错位成会话 id。
agy_extract() {
  python3 -I - "$1" "$2" <<'PY'
import json, sys
src, dst = sys.argv[1], sys.argv[2]
text = open(src, errors="replace").read().strip()
try:
    d = json.loads(text)
except ValueError:
    d = None
    for line in reversed(text.splitlines()):
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if isinstance(o, dict) and (d is None or "response" in o):
            d = o
            if "response" in o:
                break
    if d is None:
        open(dst, "w").close()
        print("\x1fagy 输出不是合法 JSON（见 events.jsonl / stderr.log）")
        sys.exit()
resp = d.get("response") or ""
with open(dst, "w") as f:
    f.write(resp)
warn = []
if d.get("status") != "SUCCESS":
    warn.append(f"agy 状态 {d.get('status')}")
if not resp.strip():
    warn.append("评审没有产出")
if d.get("denied_actions"):
    warn.append("被拒的工具调用：" + "、".join(a.get("display_name") or a.get("action") or "?" for a in d["denied_actions"]))
print(f"{d.get('conversation_id') or ''}\x1f{'；'.join(warn)}")
PY
}

# 某任务的全部 run 目录，按时间排序；第二个参数非空时去掉审查轮和评审轮（续派接的是侦察 / 施工会话）。
task_runs() {
  local m
  # 按目录名排序（先去掉 /meta）：否则「x-r3/meta」会排在「x/meta」前面。
  grep -Flx -- "task=$1" "$RUNS"/*/meta 2>/dev/null | sed 's#/meta$##' | sort | while read -r m; do
    [[ -n ${2:-} ]] && grep -Fqx -e 'stage=审查' -e 'stage=评审' "$m/meta" && continue
    echo "$m"
  done
}

main() {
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
  local wd brief deliver label task thread="" prev="" review_base="" model_src=""
  local builds=() b
  # codex 沙箱默认只读家目录。构建缓存、CLI 登录态（读凭证并在刷新时回写）只读时会报
  # read-only / token storage is not writable，按需放行；只放存在的目录，不替你创建。
  local caches=() c
  for c in "$HOME/.cache/go-build" "$HOME/.cache/golangci-lint" ${DELEGATE_WRITABLE:-}; do
    [[ -d $c ]] && caches+=("$c")
  done
  # fnm 每个 shell 在这里建 node 软链，只读时 node / npm 脚本直接失败（实测）。
  [[ -d $HOME/.local/state/fnm_multishells ]] && caches+=("$HOME/.local/state/fnm_multishells")
  mkdir -p "$STATE" "$RUNS" || return 1

  if [[ -n ${RESUME:-} ]]; then
    brief=${2:?续派用法: RESUME=<task_id|run目录> dispatch.sh - <brief.md>}
    # 找到这个任务最近一次派发：接受 task_id 或 run 目录（路径 / 目录名）。
    if [[ -d $RESUME ]]; then prev=$(cd "$RESUME" && pwd)
    elif [[ -d $RUNS/$RESUME ]]; then prev="$RUNS/$RESUME"
    else
      # 跳过没拿到会话 id 的轮次（启动即崩），续派接最近一个有效的施工 / 侦察会话。
      prev=$(task_runs "$RESUME" skip-review | while read -r b; do grep -q '^thread=.' "$b/meta" && echo "$b"; done | tail -1)
    fi
    [[ -n $prev && -f $prev/meta ]] || { echo "续派失败：找不到任务或 run「${RESUME}」" >&2; exit 2; }
    [[ $(meta_get "$prev" stage) == 审查 ]] && { echo "审查会话不续派：拿不准的意见自己读代码核实，要重审就再派 REVIEW" >&2; exit 2; }
    [[ $(meta_get "$prev" stage) == 评审 ]] && { echo "评审会话不续派：拿不准的意见自己核实，方案改了要再评就重新派 STAGE=评审" >&2; exit 2; }
    thread=$(sed -n 's/^thread=//p' "$prev/meta")
    [[ $thread =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] \
      || { echo "续派失败：$prev 里没有合法的 codex 会话 id（thread=${thread}），不能续派，请新派" >&2; exit 2; }
    task=$(sed -n 's/^task=//p' "$prev/meta"); wd=$(sed -n 's/^workdir=//p' "$prev/meta")
    deliver=$(sed -n 's/^deliver=//p' "$prev/meta"); label=$(sed -n 's/^label=//p' "$prev/meta")
    STAGE=${STAGE:-$(sed -n 's/^stage=//p' "$prev/meta")}; ORIGIN=${ORIGIN:-$(sed -n 's/^origin=//p' "$prev/meta")}
    [[ $STAGE == 施工 ]] && deliver=代码  # 侦察会话续派施工
    if [[ -z ${MODEL:-} ]]; then MODEL=$(meta_get "$prev" model); model_src=$(meta_get "$prev" model_src); fi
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
    wd=$(cd "${1:?用法: dispatch.sh <workdir> <brief.md> <结论|代码> <标签>}" && pwd) || return 2
    brief=${2:?缺 brief}; deliver=${3:?缺交付物（结论|代码）}; label=${4:?缺标签}
    task=${TASK:-"$(date +%Y%m%d)-$label"}  # 带年份：跨年同一天同标签不撞名
    if [[ -n ${TASK:-} ]] && ! grep -Fqx -- "task=$TASK" "$RUNS"/*/meta 2>/dev/null; then
      echo "TASK=$TASK 没有派发记录，返工要沿用已有任务的 task_id" >&2; exit 2
    fi
  fi
  [[ -f $brief || $brief == /dev/null ]] || { echo "brief 不存在: $brief" >&2; exit 2; }
  # worktree 的 git 元数据在主仓 .git/worktrees/<名> 下、不在工作区里：git add / status 写 index.lock 会报只读（实测）。
  # 只放行本 worktree 自己的 gitdir，不放行整个主仓 .git。
  local gd; gd=$(git -C "$wd" rev-parse --absolute-git-dir 2>/dev/null || true)
  [[ -n $gd && $gd != "$wd"/* ]] && caches+=("$gd")
  # 产物目录由本脚本固定（见下方 prompt「不写 /tmp」）；brief 再指定 /tmp 写入位置，codex 会因约束冲突停下
  local tmpw=""
  [[ ${STAGE:-} != 评审 ]] && tmpw=$(grep -nE '/tmp/' "$brief" | grep -E '写|放|存|输出|产物|临时' | grep -vE '(取消|不写|不放|不要|别写|别放|只读)[^，。；;,]{0,8}/tmp/' || true)
  [[ -n $tmpw ]] && { printf '派发拒绝：brief 指定了 /tmp 作为写入位置，和固定约束「产物一律写本次 run 目录」冲突：\n%s\n删掉这几行即可，产物目录会自动写进 prompt；只是读取 /tmp 下的输入文件不受影响。\n' "$tmpw" >&2; exit 2; }
  case $deliver in 结论|代码) ;; *) echo "交付物只能是 结论 或 代码" >&2; exit 2 ;; esac
  if [[ -z $label || $label == */* || $label == *$'\n'* ]]; then
    echo "标签不能为空，也不能包含斜杠或换行。" >&2
    return 2
  fi
  local stage=${STAGE:-}; [[ -z $stage ]] && { [[ $deliver == 代码 ]] && stage=施工 || stage=侦察; }
  # 只认这几个值：写错的 STAGE 会被当成新环节照常派出去，既不走对应逻辑，台账也多出一个怪分组。
  case $stage in
    侦察|施工|评审) ;;
    审查) [[ -n $review_base ]] || { echo "审查只能经 REVIEW=<task_id> 派发，不能手写 STAGE=审查" >&2; exit 2; } ;;
    *) echo "STAGE 只能是 侦察 / 施工 / 评审（审查经 REVIEW= 派发），收到「${stage}」" >&2; exit 2 ;;
  esac
  if [[ $stage == 评审 ]]; then
    [[ -n $prev ]] && { echo "评审不续派，方案改了就重新派 STAGE=评审" >&2; exit 2; }
    [[ $deliver == 结论 ]] || { echo "评审的交付物只能是 结论" >&2; exit 2; }
  fi
  local origin=${ORIGIN:-me}
  local backend=codex default_model model slug effort=${EFFORT:-medium} to=${TIMEOUT:-1800}
  if [[ $stage == 评审 ]]; then
    # 默认交给另一个模型族（agy 的 Gemini）；MODEL 是 codex 模型（完整名或系列名）时走 codex，便于和 astra 配对比较。
    # MODEL=default 指 agy 自己的默认模型。
    default_model=${DESIGN_REVIEW_MODEL:-gemini-4-carbon-medium}
    slug=$(latest_model "$default_model"); default_model=${slug:-$default_model}
    model=${MODEL:-$default_model}
    slug=$(latest_model "$model")
    if [[ -n $slug || $model == gpt-* ]]; then model=${slug:-$model}; else backend=agy; effort=${EFFORT:-model}; fi
  else
    local family=${DELEGATE_MODEL_FAMILY:-sol}; [[ $stage == 审查 ]] && family=${REVIEW_MODEL_FAMILY:-astra}
    default_model=$(latest_model "$family")
    model=${MODEL:-${default_model:-default}}
    if [[ $model != default ]]; then
      slug=$(latest_model "$model")
      model=${slug:-$model}  # 缓存里查不到就原样交给 codex，名字不对它会直接报错
    fi
  fi
  [[ -n $model_src ]] || { [[ $model == "${default_model:-default}" ]] && model_src=default || model_src=override; }
  [[ $model == default ]] && model=
  if ! command -v "$backend" >/dev/null; then
    echo "缺少命令：${backend}，请先安装并登录，确认它在 PATH 里。" >&2
    [[ $backend == agy ]] && echo "没有 agy 时可用 MODEL=astra（或 DESIGN_REVIEW_MODEL=astra）让评审走 codex 只读会话。" >&2
    return 127
  fi

  local base="$RUNS/$(date +%Y%m%d-%H%M%S)-$backend-$label"
  [[ $stage == 审查 ]] && base+=-review; [[ $stage == 评审 ]] && base+=-design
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
    if [[ -z $prev && -z $review_base && $stage != 评审 ]]; then
      echo; echo "---"; echo
      cat "$DG/../references/envelope.md"
      # 个人环境特有的红线写在私有覆盖层，存在就接在通用约束后面；不写进仓库里的 envelope.md。
      [[ -f $LOCAL_ENVELOPE ]] && { echo; cat "$LOCAL_ENVELOPE"; }
      echo
      if [[ $deliver == 代码 ]]; then cat "$DG/../references/report-code.md"; else cat "$DG/../references/report-result.md"; fi
    fi
  } > "$run/prompt.md"

  local net=true cmd stdin_file="$run/prompt.md"
  if [[ $backend == agy ]]; then
    # 权限用 agy 默认的自动审核；--mode plan 不保证只读（实测照样写文件），headless 下还会停在等计划确认。
    # prompt 走参数：单个参数有长度上限，材料长时改为让它读 run 目录里的 prompt.md。stdin 给 /dev/null，免得被当成追加输入。
    local agy_prompt
    cmd=(agy --output-format json --print-timeout "${to}s")
    [[ -n $model ]] && cmd+=(--model "$model")
    [[ -n ${EFFORT:-} ]] && cmd+=(--effort "$EFFORT")
    local d; for d in ${ADD_DIRS:-}; do cmd+=(--add-dir "$d"); done
    if (( $(wc -c < "$run/prompt.md") < 100000 )); then
      agy_prompt=$(cat "$run/prompt.md")
    else
      cmd+=(--add-dir "$run")
      agy_prompt="# 方案评审任务 ${task}

本次评审的完整材料和要求在 $run/prompt.md，文件较长：先分段读到末尾，再按其中的要求评审。你的最后一条回复就是评审报告。"
    fi
    cmd+=(-p "$agy_prompt"); stdin_file=/dev/null
    to=$(( to + 60 ))  # 让 agy 自己的 --print-timeout 先到点，交回部分结果和 AGY_ERROR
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
    # 放行整个 runs/：resume 不接受 --add-dir，续派的 -rN 产物目录靠首派时的放行才可写。
    cmd+=(-s workspace-write -C "$wd" --add-dir "$RUNS")
    local c; for c in ${caches[@]+"${caches[@]}"}; do cmd+=(--add-dir "$c"); done
    local d; for d in ${ADD_DIRS:-}; do cmd+=(--add-dir "$d"); done
    cmd+=(--json -o "$run/final.md" -)
  fi
  fi

  local start rc attempt; start=$(date +%s)
  for attempt in 1 2; do
    (cd "$wd" && "$timeout_cmd" "$to" "${cmd[@]}") < "$stdin_file" > "$run/events.jsonl" 2> "$run/stderr.log"
    rc=$?
    # 模型容量报错（很快退出、无产出）自动重试一次；agy 的可重试错误在 stderr 的 AGY_ERROR 行里标 retryable，
    # 它的 stdout 是整份回复，可能引用到这些字样，不拿来匹配。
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

  local new_thread awarn=""
  if [[ $backend == agy ]]; then
    IFS=$'\x1f' read -r new_thread awarn < <(agy_extract "$run/events.jsonl" "$run/final.md")
    if [[ -n $awarn ]]; then
      warn="${warn:+${warn}；}$awarn"; echo "警告：$awarn" >&2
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
backend=$backend
model=${model:-default}
model_src=$model_src
effort=$effort
approval=$([[ $backend == agy ]] && echo agy_default || echo "${APPROVAL:-auto_review}")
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
  python3 "$DG/ledger.py" auto "$run" || echo "台账自动记录失败（不影响产物）" >&2
  echo "task=$task exit=$rc secs=$secs run=$run"
  if (( rc != 0 )); then
    echo "派发失败（退出码 ${rc}），详见 $run/stderr.log" >&2
  fi
  return "$rc"
}

main "$@"; exit $?
