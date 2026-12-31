#!/usr/bin/env bash
# 把契约派给独立会话（codex / agy / claude）执行。必须放后台异步调用，不自己写等待循环；结束时打印 task / run 并自动记台账。
#
# 新派：dispatch.sh <workdir> <brief.md> <结论|代码> <标签>
# 续派：RESUME=<task_id | run 目录> dispatch.sh - <brief.md>     # brief 只写增量（仅 codex 会话支持续派）
# 返工开新会话：TASK=<原 task_id> dispatch.sh <workdir> <brief.md> <结论|代码> <标签>   # 记到原任务下
# 审查：REVIEW_BASE=<ref> dispatch.sh <workdir> <标签>   # 每次新开只读会话，独立审查相对 Git 基线的变更
# 侦察转施工：TASK=<原 task_id> dispatch.sh <workdir> <brief.md> 代码 <标签>
# 方案评审：STAGE=评审 dispatch.sh <workdir> <评审材料.md> 结论 <标签>   # 施工前评方案；默认选与当前 Lead 异构的模型族，无状态不续派
# 独立评估：STAGE=评估 dispatch.sh <workdir> <brief.md> 结论 <标签>   # 不给主管结论的第二视角；默认与评审相同的异构路由，无状态不续派
#
#   交付物「结论」：侦察、排查、盘点、评审、评估、审查；工作区出现改动会告警。支持 codex / agy / claude 后端。
#   交付物「代码」：施工。现阶段固定走 codex（workspace-write 沙箱 + RESUME 续派）。
#   配置从 $AGENT_LEAD_CONFIG（默认 $RSTACK_HOME/config/agent-lead.json）读取，格式见 config.example.json：
#     侦察 / 施工默认 codex 最新 sol（medium），审查默认 codex 最新 astra（high）；
#     方案评审默认选异构模型族：Lead 非 agy 时走 agy（gemini-4-carbon-medium），Lead 为 agy 时自动切到 codex 最新 astra（high）。
#     当前 Lead（lead_cli / lead_model）优先从会话环境自动识别，识别不到回退配置 lead，也可传 LEAD_CLI / LEAD_MODEL 覆盖，自动记入台账。
#     CLI=codex|agy|claude 指定后端，MODEL 写完整名或 codex 系列名（terra = 该系列最新版），MODEL=default 用后端自身配置；
#     和该环节默认路由不同的记为 model_src=override。续派、审查后的修复沿用首派的模型。
#
# 环境变量：STAGE=侦察|施工|评审|评估（不写按交付物推断：代码 → 施工，结论 → 侦察；审查只能经 REVIEW_BASE= 进入）；ORIGIN=user|me（默认 me）；
#   CLI / MODEL / EFFORT / LEAD_CLI / LEAD_MODEL / TIMEOUT（秒，默认 1800）/ ADD_DIRS="dir1 dir2" 额外可写或可读目录；
#   SERVICE_TIER（codex 服务档）；APPROVAL=user 关掉 codex auto 审批；DELEGATE_WRITABLE="dir1 dir2" 长期放行的可写目录；
#   RSTACK_HOME（默认 ~/.rstack）：台账和产物在 $RSTACK_HOME/state/delegate/；$RSTACK_HOME/config/envelope.local.md 自动接在固定约束后。
# 脚本写在 main 函数里：bash 先读完整个函数再执行，运行中改本文件不会让正在跑的派发崩溃。
set -uo pipefail
umask 077

meta_get() { sed -n "s/^$2=//p" "$1/meta"; }

# 某任务的全部 run 目录，按时间排序；第二个参数非空时去掉审查轮和评审轮（续派接的是侦察 / 施工会话）。
task_runs() {
  local m
  # 按目录名排序（先去掉 /meta）：否则「x-r3/meta」会排在「x/meta」前面。
  grep -Flx -- "task=$1" "$RUNS"/*/meta 2>/dev/null | sed 's#/meta$##' | sort | while read -r m; do
    [[ -n ${2:-} ]] && grep -Fqx -e 'stage=审查' -e 'stage=评审' -e 'stage=评估' "$m/meta" && continue
    echo "$m"
  done
}

trap_active_cleanup() {
  # 把路径展开进 EXIT trap，main 返回后局部变量已失效。
  trap "rm -f -- $(printf '%q ' "$@")" EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
}

mark_active() {
  local active_dir=$1 run_name=$2 wd=$3 repo_root=$4 deliver=$5 stage=$6 previous=${7:-}
  local marker="$active_dir/$run_name.active" pending="$active_dir/.$run_name.pending"
  mkdir -p -- "$active_dir" || return 1
  if [[ -n $previous ]]; then
    trap_active_cleanup "$marker" "$pending" "$previous"
  else
    trap_active_cleanup "$marker" "$pending"
  fi
  # 先发布完整标记，再扫描其他派发，避免读到并发写入的半个标记。
  printf 'pid=%s\nworkdir=%s\nrepo_root=%s\ndeliver=%s\nstage=%s\n' \
    "$$" "$wd" "$repo_root" "$deliver" "$stage" > "$pending" &&
    mv -f -- "$pending" "$marker" || { rm -f -- "$pending"; return 1; }

  if [[ -n $previous ]]; then
    # Keep the early marker visible until the run marker is published.
    rm -f -- "$previous"
    return
  fi

  local other contents line pid other_wd other_root other_deliver pass vanished warned=0
  for pass in 1 2; do
    vanished=0
    for other in "$active_dir"/*.active; do
      [[ $other != "$marker" ]] || continue
      if [[ ! -f $other ]] || ! contents=$(cat -- "$other" 2>/dev/null); then
        [[ -e $other ]] || vanished=1
        continue
      fi
      pid="" other_wd="" other_root="" other_deliver=""
      while IFS= read -r line; do
        case $line in
          pid=*) pid=${line#*=} ;;
          workdir=*) other_wd=${line#*=} ;;
          repo_root=*) other_root=${line#*=} ;;
          deliver=*) other_deliver=${line#*=} ;;
        esac
      done <<< "$contents"
      [[ $pid =~ ^[1-9][0-9]*$ ]] || continue
      if ! kill -0 "$pid" 2>/dev/null; then
        rm -f -- "$other"
        continue
      fi
      [[ ${repo_root:-$wd} == "${other_root:-$other_wd}" && $warned == 0 ]] || continue
      case "$deliver/$other_deliver" in
        结论/代码|代码/结论)
          printf '警告：同工作区读写并发（%s，活跃派发 %s），可能导致快照或 HEAD 漂移、读到半成品。\n' \
            "${repo_root:-$wd}" "${other##*/}" >&2
          warned=1
          ;;
      esac
    done
    (( vanished )) || break
  done
  return 0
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
  if [[ ${REVIEW+x} ]]; then
    echo '旧 REVIEW=<task_id> 已移除，请改用 REVIEW_BASE=<ref> dispatch.sh <workdir> <标签>' >&2
    return 2
  fi
  if [[ ${REVIEW_BASE+x} && ${RESUME+x} ]]; then
    echo "REVIEW_BASE 和 RESUME 不能同时指定。" >&2
    return 2
  fi
  if [[ ${STAGE:-} == 审查 && -z ${RESUME:-} ]]; then
    echo "审查只能经 REVIEW_BASE=<ref> 派发，不能手写 STAGE=审查" >&2
    return 2
  fi
  if [[ ${RSTACK_DISPATCHED:-} == 1 ]]; then
    echo "拒绝递归派发：当前已在 dispatch 子会话内（RSTACK_DISPATCHED=1），执行者只按契约完成任务或停下汇报。" >&2
    return 2
  fi
  local DG; DG=$(cd "$(dirname "$0")" && pwd)
  local refs="$DG/../references" helper="$DG/dispatch_helper.py"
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
  local wd brief="" deliver label task thread="" prev="" repo_root=""
  local review_ref="" review_head="" diff_base="" early_active=""
  local review_cached=0 review_committed=0 review_staged=0
  local prev_backend="" prev_model="" prev_src="" b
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
    local prev_stage; prev_stage=$(meta_get "$prev" stage)
    task=$(meta_get "$prev" task)
    if [[ ${STAGE+x} && $STAGE != "$prev_stage" ]]; then
      printf '续派不能跨阶段（原阶段「%s」，收到「%s」）。请用 TASK=%s 开新会话。\n' "$prev_stage" "$STAGE" "$task" >&2
      return 2
    fi
    [[ $prev_stage == 审查 ]] && { echo "审查会话不续派：要重审就再派 REVIEW_BASE=<ref>" >&2; exit 2; }
    [[ $prev_stage == 评审 ]] && { echo "评审会话不续派：拿不准的意见自己核实，方案改了要再评就重新派 STAGE=评审" >&2; exit 2; }
    [[ $prev_stage == 评估 ]] && { echo "评估会话不续派：要补材料就用 TASK=$task STAGE=评估 新派" >&2; exit 2; }
    prev_backend=$(meta_get "$prev" backend); prev_backend=${prev_backend:-codex}
    [[ $prev_backend == codex ]] || { echo "续派失败：$prev 的后端是 ${prev_backend}（无状态），仅 codex 会话支持 RESUME，请用 TASK=$(meta_get "$prev" task) 新派" >&2; exit 2; }
    # 上一轮没记评定就不续派：首轮停下的轮次最容易漏记，而它们正是契约缺口的主要样本。
    [[ ${ALLOW_UNSCORED:-} == 1 ]] || python3 -I "$DG/ledger.py" scored "$prev" || exit 2
    thread=$(sed -n 's/^thread=//p' "$prev/meta")
    [[ $thread =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] \
      || { echo "续派失败：$prev 里没有合法的 codex 会话 id（thread=${thread}），不能续派，请新派" >&2; exit 2; }
    wd=$(meta_get "$prev" workdir)
    local prior_thread_rounds=0
    while IFS= read -r b; do
      if grep -Fqx -- "thread=$thread" "$b/meta" && ! grep -Fqx 'exit_type=startup_failure' "$b/meta"; then
        (( prior_thread_rounds += 1 ))
      fi
    done < <(task_runs "$task")
    if (( prior_thread_rounds >= 3 )); then
      printf '警告：本次 RESUME= 将是同一会话第 %s 轮。后续跨阶段返工请用 TASK=%s 开干净新会话。\n' \
        "$(( prior_thread_rounds + 1 ))" "$task" >&2
    fi
    deliver=$(sed -n 's/^deliver=//p' "$prev/meta"); label=$(sed -n 's/^label=//p' "$prev/meta")
    STAGE=$prev_stage; ORIGIN=${ORIGIN:-$(meta_get "$prev" origin)}
    prev_model=$(meta_get "$prev" model); prev_src=$(meta_get "$prev" model_src)
  else
    if [[ ${REVIEW_BASE+x} ]]; then
      if (( $# != 2 )) || [[ -z $1 ]]; then
        echo '用法：REVIEW_BASE=<ref> dispatch.sh <workdir> <标签>' >&2
        return 2
      fi
      wd=$(cd -- "$1" >/dev/null && pwd -P) || return 2
      label=$2; deliver=结论; STAGE=审查; review_ref=$REVIEW_BASE
      repo_root=$(git --no-optional-locks -C "$wd" rev-parse --show-toplevel 2>/dev/null) || repo_root=""
      # 在读 HEAD 和基线前登记。产物目录仍在校验通过后才分配。
      local review_marker="pending-review-$$"
      if mark_active "$STATE/active" "$review_marker" "${repo_root:-$wd}" "$repo_root" "$deliver" "$STAGE"; then
        early_active="$STATE/active/$review_marker.active"
      else
        echo "警告：无法登记活跃派发，继续派发。" >&2
      fi
      if [[ -z $repo_root ]] ||
         ! review_head=$(git --no-optional-locks -C "$repo_root" rev-parse --verify HEAD 2>/dev/null); then
        echo "审查需要有 HEAD 提交的 Git 工作区：$wd" >&2
        return 2
      fi
      wd=$repo_root
      local base_sha branch_ref
      if [[ -z $review_ref ]] ||
         ! base_sha=$(git --no-optional-locks -C "$wd" rev-parse --verify --end-of-options "${review_ref}^{commit}" 2>/dev/null); then
        echo "审查基线不是有效的 Git 提交引用：$review_ref" >&2
        return 2
      fi
      diff_base=$base_sha
      # HEAD 也会展开为本地分支名，但在审查入口中它表示精确提交。
      branch_ref=$(git --no-optional-locks -C "$wd" rev-parse --symbolic-full-name --verify --end-of-options "$review_ref" 2>/dev/null)
      if [[ $review_ref != HEAD && ( $branch_ref == refs/heads/* || $branch_ref == refs/remotes/* ) ]]; then
        if ! diff_base=$(git --no-optional-locks -C "$wd" merge-base -- HEAD "$review_ref"); then
          echo "无法计算分支「$review_ref」的共同祖先：历史可能不相交或仓库是浅克隆，请 fetch 补全历史或改传具体提交 SHA。" >&2
          return 2
        fi
      fi
      local layer diff_rc untracked changed=0 diff_args
      for layer in worktree index committed staged; do
        case $layer in
          worktree) diff_args=("$diff_base") ;;
          index) diff_args=(--cached "$diff_base") ;;
          committed) diff_args=("$diff_base" HEAD) ;;
          staged) diff_args=(--cached HEAD) ;;
        esac
        diff_rc=0
        git --no-optional-locks -C "$wd" diff --quiet "${diff_args[@]}" -- || diff_rc=$?
        if (( diff_rc > 1 )); then
          echo "无法检查相对基线的改动：$diff_base ($layer)" >&2
          return 2
        fi
        (( diff_rc == 0 )) && continue
        changed=1
        case $layer in
          index) review_cached=1 ;;
          committed) review_committed=1 ;;
          staged) review_staged=1 ;;
        esac
      done
      if (( changed == 0 )); then
        untracked=$(git --no-optional-locks -C "$wd" ls-files --others --exclude-standard --) || return 2
        if [[ -z $untracked ]]; then
          echo "相对基线无变更，无需审查" >&2
          return 2
        fi
      fi
    else
      wd=$(cd "${1:?用法: dispatch.sh <workdir> <brief.md> <结论|代码> <标签>}" && pwd -P) || return 2
      brief=${2:?缺 brief}; deliver=${3:?缺交付物（结论|代码）}; label=${4:?缺标签}
    fi
    task=${TASK:-"$(date +%Y%m%d)-$label"}  # 带年份：跨年同一天同标签不撞名
    if [[ -n ${TASK:-} ]] && ! grep -Fqx -- "task=$TASK" "$RUNS"/*/meta 2>/dev/null; then
      echo "TASK=$TASK 没有派发记录，返工要沿用已有任务的 task_id" >&2; exit 2
    fi
    if [[ -n ${TASK:-} && ${ALLOW_UNSCORED:-} != 1 ]]; then
      local last
      if [[ ${STAGE:-} == 审查 ]]; then
        last=$(task_runs "$TASK" | tail -1)
        python3 -I "$DG/ledger.py" scored "$last" --strict || exit 2
      else
        if [[ ${STAGE:-} == 评估 ]]; then last=$(task_runs "$TASK" | tail -1)
        else last=$(task_runs "$TASK" skip-review | tail -1); fi
        [[ -z $last ]] || python3 -I "$DG/ledger.py" scored "$last" || exit 2
      fi
    fi
    # 同一天同标签的新派会混淆台账归属和续派。
    if [[ -z ${TASK:-} ]]; then
      local dup; dup=$(grep -Flx -- "task=$task" "$RUNS"/*/meta 2>/dev/null | sed 's#/meta$##' | sort)
      if [[ -n $dup ]]; then
        printf '派发拒绝：task_id「%s」已存在：\n%s\n返工或同一任务的后续轮次用 TASK=%s（新会话）或 RESUME=%s（续派）；不相干的新任务换个标签。\n' \
          "$task" "$(sed 's/^/  - /' <<<"$dup")" "$task" "$task" >&2
        exit 2
      fi
    fi
  fi
  [[ -n $diff_base || -f $brief || $brief == /dev/null ]] || { echo "brief 不存在: $brief" >&2; exit 2; }
  # worktree 的 git 元数据在主仓 .git/worktrees/<名> 下、不在工作区里：git add / status 写 index.lock 会报只读（实测），
  # git write-tree / 远端检查打包树对象时还会写主仓共享对象库 .git/objects；只放行本 worktree 的 gitdir 与共享 objects，不放行整个主仓 .git。
  local gd; gd=$(git --no-optional-locks -C "$wd" rev-parse --absolute-git-dir 2>/dev/null || true)
  [[ -n $gd && $gd != "$wd"/* ]] && add_cache_dir "$gd"
  local gcd; gcd=$(git --no-optional-locks -C "$wd" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)
  [[ -n $gcd && $gcd != "$gd" && $gcd != "$wd"/* && -d $gcd/objects ]] && add_cache_dir "$gcd/objects"
  case $deliver in 结论|代码) ;; *) echo "交付物只能是 结论 或 代码" >&2; exit 2 ;; esac
  if [[ -z $label || $label == */* || $label == *$'\n'* ]]; then
    echo "标签不能为空，也不能包含斜杠或换行。" >&2
    return 2
  fi
  local stage=${STAGE:-}; [[ -z $stage ]] && { [[ $deliver == 代码 ]] && stage=施工 || stage=侦察; }
  # 只认这几个值：写错的 STAGE 会被当成新环节照常派出去，既不走对应逻辑，台账也多出一个怪分组。
  case $stage in
    侦察|施工|评审|评估) ;;
    审查) [[ -n $diff_base ]] || return 2 ;;
    *) echo "STAGE 只能是 侦察 / 施工 / 评审 / 评估（审查经 REVIEW_BASE= 派发），收到「${stage}」" >&2; exit 2 ;;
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
  local required_refs=() template
  if [[ $stage == 审查 ]]; then
    required_refs=(review.md)
  elif [[ $stage == 评审 ]]; then
    required_refs=(design-review.md)
  elif [[ -z $prev ]]; then
    if [[ $deliver == 代码 ]]; then
      required_refs=(envelope.md envelope-code.md report-code.md)
    else
      required_refs=(envelope.md report-result.md)
    fi
  fi
  for template in ${required_refs[@]+"${required_refs[@]}"}; do
    if [[ ! -f $refs/$template || ! -r $refs/$template ]]; then
      printf '派发拒绝：缺少或无法读取所需模板：%s\n' "$refs/$template" >&2
      return 2
    fi
  done
  local origin=${ORIGIN:-me}
  local resolved backend model model_src effort to lead_cli lead_model cfg_dir
  resolved=$(python3 -I "$helper" resolve-config "$stage" "$prev_backend" "$prev_model" "$prev_src") || exit 2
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
  local snapshot="" tmpw="" gitw=""
  if [[ $stage != 审查 ]]; then
    # 校验、归档和 prompt 一律使用同一份 brief，后续不再读取原路径。
    snapshot=$(mktemp "$STATE/.brief.XXXXXX") || return 1
    trap_active_cleanup "$snapshot"
    cp -- "$brief" "$snapshot" || return 1
    if [[ $deliver == 代码 ]]; then
      tmpw=$(grep -nE '/tmp/' "$snapshot" | grep -E '写|放|存|输出|产物|临时' | grep -vE '(取消|不写|不放|不要|别写|别放|只读)[^，。；;,]{0,8}/tmp/' || true)
      if [[ -n $tmpw ]]; then
        printf '派发拒绝：brief 指定了 /tmp 作为写入位置，和固定约束「产物一律写本次 run 目录」冲突：\n%s\n删掉这几行即可，产物目录会自动写进 prompt；只是读取 /tmp 下的输入文件不受影响。\n' "$tmpw" >&2
        return 2
      fi
      gitw=$(python3 -I "$helper" git-write-conflicts "$snapshot") || return 2
      if [[ -n $gitw ]]; then
        printf '派发拒绝：brief 要求执行 git commit 或 git push，与固定信封冲突：\n%s\n请交由主会话提交或推送，并删掉 brief 里的对应要求。确需放行时，在「## 业务风险」或「## Business Risk」中明确写出放行的命令，或使用 <!-- allow-git-write: git commit --> 逐项放行。\n' "$gitw" >&2
        return 2
      fi
    fi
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
  if [[ -n $snapshot ]]; then
    mv -- "$snapshot" "$run/brief.md" || { rmdir -- "$run"; return 1; }
  fi
  if [[ -z $repo_root ]]; then
    repo_root=$(git --no-optional-locks -C "$wd" rev-parse --show-toplevel 2>/dev/null) || repo_root=""
  fi
  if [[ -n $early_active ]]; then
    mark_active "$STATE/active" "${run##*/}" "$wd" "$repo_root" "$deliver" "$stage" "$early_active" ||
      echo "警告：无法用产物目录名更新活跃标记，继续派发。" >&2
  elif [[ $stage != 审查 ]]; then
    mark_active "$STATE/active" "${run##*/}" "$wd" "$repo_root" "$deliver" "$stage" ||
      echo "警告：无法登记活跃派发，继续派发。" >&2
  fi

  # 基线：不提交，靠 HEAD + status + diff 记录派发前状态，复核和回滚都以它为准。
  local branch="" head="" st=""
  if git --no-optional-locks -C "$wd" rev-parse --verify -q HEAD >/dev/null 2>&1; then
    git --no-optional-locks -C "$wd" rev-parse HEAD > "$run/base.head"
    git --no-optional-locks -C "$wd" status --porcelain -uall > "$run/base.status"
    git --no-optional-locks -C "$wd" diff HEAD > "$run/base.diff"
    branch=$(git --no-optional-locks -C "$wd" branch --show-current); head=$(git --no-optional-locks -C "$wd" log -1 --format='%h %s')
    st=$(git --no-optional-locks -C "$wd" status --short | head -30)
  fi

  # 信封：派发时刻的工作区快照 + 我写的契约 + 固定约束与汇报格式。
  {
    if [[ $stage == 审查 ]]; then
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
    [[ $stage != 审查 && $stage != 评审 ]] && echo "- 本次产物目录：${run}（中间结果、报告、脚本一律写在这里，不写 /tmp）"
    echo; echo "---"; echo
    if [[ $stage == 审查 ]]; then
      echo "## 审查对象"; echo
      echo "- 基线引用：\`$review_ref\`，diff 基线提交：\`$diff_base\`"
      echo "- 查看已跟踪文件的完整变更：\`git --no-optional-locks diff $diff_base\`"
      if (( review_cached )); then
        echo "- 单独查看暂存区相对基线的变更：\`git --no-optional-locks diff --cached $diff_base\`"
      fi
      if (( review_staged )) && [[ $diff_base != "$review_head" ]]; then
        echo "- 单独查看暂存区相对当前提交的变更：\`git --no-optional-locks diff --cached HEAD\`"
      fi
      if (( review_committed )); then
        echo "- 单独查看已提交层相对基线的变更：\`git --no-optional-locks diff $diff_base HEAD\`"
      fi
      echo "- 找出未跟踪文件并逐个读取：\`git --no-optional-locks status --porcelain -uall\`"
      if [[ $diff_base != "$review_head" ]]; then
        echo "- 查看基线以来的提交：\`git --no-optional-locks log --oneline $diff_base..HEAD\`"
      fi
      echo; echo "---"; echo
      cat "$refs/review.md" || return 2
      [[ -f $LOCAL_ENVELOPE ]] && { echo; echo "## 仓库红线（按此审查，执行者也受它约束）"; echo; cat "$LOCAL_ENVELOPE"; }
    elif [[ $stage == 评审 ]]; then
      echo "## 评审材料（主会话提供：目标、方案、已拍板的约束）"; echo
      cat "$run/brief.md" || return 1
      echo; echo "---"; echo
      cat "$refs/design-review.md" || return 2
      [[ -f $LOCAL_ENVELOPE ]] && { echo; echo "## 仓库红线（方案也要守，执行者受它约束）"; echo; cat "$LOCAL_ENVELOPE"; }
    else
      cat "$run/brief.md" || return 1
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
    if [[ -z $prev && $stage != 审查 && $stage != 评审 ]]; then
      echo; echo "---"; echo
      cat "$refs/envelope.md" || return 2
      if [[ $deliver == 代码 ]]; then
        echo
        cat "$refs/envelope-code.md" || return 2
      fi
      # 个人环境特有的红线写在私有覆盖层，存在就接在通用约束后面；不写进仓库里的 envelope.md。
      [[ -f $LOCAL_ENVELOPE ]] && { echo; cat "$LOCAL_ENVELOPE"; }
      echo
      if [[ $deliver == 代码 ]]; then
        cat "$refs/report-code.md" || return 2
      else
        cat "$refs/report-result.md" || return 2
      fi
    elif [[ -n $prev && $deliver == 代码 ]]; then
      echo; echo "---"; echo
      echo "## Fixed Resumption Constraints (Appended by the Script)"; echo
      echo "- Prefer reusing existing boundaries or deleting redundant paths. If the fix requires introducing persistent state, concurrency locks, version fields, or compatibility layers that expand behavioral, persistence, or compatibility commitments beyond the incremental contract, stop and report the design trade-off first."
    fi
  } > "$run/prompt.md" || return 1

  local net=true cmd stdin_file="$run/prompt.md"
  if [[ $backend == agy ]]; then
    # 权限用 agy 默认的自动审核；--mode plan 不保证只读（实测照样写文件），headless 下还会停在等计划确认。
    # prompt 走参数：单个参数有长度上限，材料长时改为让它读 run 目录里的 prompt.md。stdin 给 /dev/null，免得被当成追加输入。
    local agy_prompt agy_head
    cmd=(agy --output-format json --print-timeout "${to}s")
    [[ -n $model ]] && cmd+=(--model "$model")
    [[ -n $effort && $effort != model ]] && cmd+=(--effort "$effort")
    [[ $stage == 侦察 || $stage == 评估 ]] && cmd+=(--add-dir "$run")
    if [[ $stage != 审查 ]]; then
      local d; for d in ${ADD_DIRS:-}; do cmd+=(--add-dir "$d"); done
    fi
    if (( $(wc -c < "$run/prompt.md") < 100000 )); then
      agy_prompt=$(cat "$run/prompt.md")
    else
      [[ $stage != 侦察 && $stage != 评估 ]] && cmd+=(--add-dir "$run")
      if [[ $stage == 评审 ]]; then agy_head="# 方案评审任务 ${task}"
      elif [[ $stage == 审查 ]]; then agy_head="# 审查任务 ${task}"
      else agy_head="# 任务 ${task}（交付物：$deliver · 阶段：${stage}）"; fi
      agy_prompt="${agy_head}

本次任务的完整材料和要求在 $run/prompt.md，文件较长：先分段读到末尾，再按其中的要求执行。你的最后一条回复就是完整报告。"
      if [[ $stage == 审查 ]]; then
        agy_prompt+=$'\n\n## 派发时的工作区快照（脚本自动采集，以此为准）\n\n'
        agy_prompt+="- 工作目录：$wd"
      fi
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
    if [[ $stage != 审查 ]]; then
      local d; for d in ${ADD_DIRS:-}; do cmd+=(--add-dir "$d"); done
    fi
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
    (
      if ! command -v "$backend" >/dev/null; then
        echo "缺少命令：${backend}，请先安装并登录，确认它在 PATH 里。" >&2
        [[ $backend == agy ]] && echo "没有 agy 时可用 CLI=codex MODEL=astra 走 codex 只读会话。" >&2
        exit 127
      fi
      unset REVIEW REVIEW_BASE RESUME TASK STAGE
      cd "$wd" && RSTACK_DISPATCHED=1 RSTACK_PARENT_RUN=${run##*/} RSTACK_PARENT_TASK=$task \
        "$timeout_cmd" "$to" "${cmd[@]}"
    ) < "$stdin_file" > "$run/events.jsonl" 2> "$run/stderr.log"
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
    git --no-optional-locks -C "$wd" diff "$(cat "$run/base.head")" > "$run/after.diff"
    git --no-optional-locks -C "$wd" status --porcelain -uall > "$run/after.status"
    local head_now; head_now=$(git --no-optional-locks -C "$wd" rev-parse HEAD)
    [[ $head_now != "$(cat "$run/base.head")" ]] && warn="执行期间 HEAD 从 $(cut -c1-12 "$run/base.head") 变成 ${head_now:0:12}（有人提交或切了分支）" && echo "警告：$warn" >&2
    if ! cmp -s "$run/base.status" "$run/after.status" || ! git --no-optional-locks -C "$wd" diff HEAD | cmp -s - "$run/base.diff" || [[ -n $warn ]]; then
      diffstat=$(git --no-optional-locks -C "$wd" diff --shortstat "$(cat "$run/base.head")" | sed 's/^ *//')
      [[ -z $diffstat ]] && diffstat="工作区有变化（见 after.status）"
      [[ $deliver == 结论 ]] && warn="${warn:+${warn}；}交付物是结论却改动了工作区（${diffstat}）" && echo "警告：交付物是结论却改动了工作区" >&2
    fi
  fi

  local new_thread hwarn="" hexit=0 hout=""
  if [[ $backend == agy || $backend == claude ]]; then
    # US 不是 IFS 空白，空会话 id 不会让告警错位。
    hout=$(python3 -I "$helper" headless-extract "$backend" "$run/events.jsonl" "$run/final.md") || hexit=$?
    if (( hexit != 0 )); then
      hwarn="headless-extract 退出码 ${hexit}"
    else
      IFS=$'\x1f' read -r new_thread hwarn <<< "$hout"
    fi
    if [[ -n $hwarn ]]; then
      warn="${warn:+${warn}；}$hwarn"; echo "警告：$hwarn" >&2
      [[ $rc -eq 0 && ! -s $run/final.md ]] && rc=1  # 退出码 0 却没有报告，按失败处理
    elif [[ $rc -eq 0 && ! -s $run/final.md ]]; then
      warn="${warn:+${warn}；}无头提取未生成有效 final.md"; echo "警告：无头提取未生成有效 final.md" >&2
      rc=1
    fi
  else
    new_thread=$(grep -m1 -o '"thread_id":"[^"]*"' "$run/events.jsonl" 2>/dev/null | cut -d'"' -f4)
  fi
  local exit_type
  case $rc in
    0) exit_type=completed ;;
    124) exit_type=timeout ;;
    125|126|127) exit_type=startup_failure ;;
    *)
      exit_type=failed
      if [[ ! -s $run/final.md && -z $new_thread ]] &&
        { [[ ! -s $run/events.jsonl ]] || grep -qiE 'failed to (create session|initialize thread|launch)|already has an active writer|Not a directory \(os error 20\)' "$run/stderr.log"; }; then
        exit_type=startup_failure
      fi ;;
  esac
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
exit_type=$exit_type
secs=$secs
thread=${new_thread:-$thread}
resume_of=${prev:+$(basename "$prev")}
parent_run=${RSTACK_PARENT_RUN:-}
parent_task=${RSTACK_PARENT_TASK:-}
diffstat=$diffstat
warn=$warn
EOF
  if [[ $stage == 审查 ]]; then
    printf 'review_base_ref=%s\nreview_base_sha=%s\n' "$review_ref" "$diff_base" >> "$run/meta"
  fi
  python3 -I "$DG/ledger.py" auto "$run" || echo "台账自动记录失败（不影响产物）" >&2
  echo "task=$task exit=$rc secs=$secs run=$run"
  echo "复核后记评定（输出不要重定向，失败会报错）：$(python3 -I "$DG/ledger.py" note-cmd "$run" 2>/dev/null)"
  if (( rc != 0 )); then
    echo "派发失败（退出码 ${rc}），详见 $run/stderr.log" >&2
  fi
  return "$rc"
}

main "$@"; exit $?
