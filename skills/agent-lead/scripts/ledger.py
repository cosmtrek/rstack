#!/usr/bin/env python3
"""委托台账（运行状态，不进仓库）：$RSTACK_HOME/state/delegate/records.jsonl（RSTACK_HOME 默认 ~/.rstack）

  ledger.py auto <run目录>      # dispatch.sh 结束时自动调用：按 meta 追加一行客观字段（含 lead_cli / lead_model）
  ledger.py note <run目录> --verdict pass|partial|fail|stop [--cause brief|env|capability|right_stop]
                 [--gap scope|undecided|fact|external|conflict --gap-detail "具体缺在哪"] [--hand-fixed] --level 低|中|高 --task "一句话任务" --comment "一句话评价"
                 [--accepted N --rejected N --missed N]   # 审查 / 评审轮：采纳 / 驳回的意见条数，事后才发现它漏报的条数
  ledger.py scored <run目录>    # dispatch.sh 续派 / 返工前调用：上一轮没记评定就拒绝并给出补记命令
  ledger.py note-cmd <run目录>  # 打印填好 run 路径的 note 命令模板
  ledger.py stats [--since YYYY-MM-DD] [--by-model] [--by-lead]   # 按任务聚合的固定口径；可按执行模型或 Lead 模型拆开
  ledger.py list [--last N]
  ledger.py efficiency [--since YYYY-MM-DD]  # 执行效率、摩擦归因、三端主会话与派发 token 比例

verdict：stop = 中途停下待续派（要填 cause）；pass / partial / fail 是这一轮复核后的结论。
cause：brief = 我的契约写错或缺；env = 环境 / 凭证 / 基础设施；capability = 执行者能力；right_stop = 本该停下的取舍。
gap：cause=brief / right_stop 时契约缺在哪——scope 范围画窄漏了同一行为的其他入口；undecided 口径未定；
     fact 仓库事实写错或过期；external 外部系统真实行为不清、只做了离线验收；conflict 约束互相冲突。
     具体缺了哪条规则写 --gap-detail（自由文本），复盘按它找「契约总在哪类地方缺」。
hand_fixed：复核后我对它的产出做了实质性补改（逻辑、漏端、补测试、回退误改）；1~3 行的文案 / 注释 / lint 收尾不算。
审查轮（stage=审查）和评审轮（stage=评审，施工前评方案）的 verdict 评报告本身，可不填 cause；不计入施工任务的轮次和通过率，stats 单列。
施工任务按有没有审查过分两行，直接对比两边的一次通过和手修。
model_src：override = 用的模型和该环节默认不同（在试模型），default = 默认模型。
"""
import argparse
import collections
import contextlib
import datetime
import fcntl
import glob
import importlib.util
import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile

DEFAULT_SINCE = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()

RSTACK_HOME = os.path.expanduser(os.environ.get("RSTACK_HOME") or "~/.rstack")
STATE = os.path.join(RSTACK_HOME, "state", "delegate")
LEDGER = os.path.join(STATE, "records.jsonl")
RUNS = os.path.join(STATE, "runs")
# 审查（施工后审 diff）和评审（施工前评方案）都只记采纳 / 驳回 / 漏报，不计入施工任务。
REVIEW_STAGES = ("审查", "评审")
RUN_TS = re.compile(r"^(\d{8}-\d{6})-")
DISPATCH_HEAD = ("# 方案评审任务 ", "# 审查任务 ", "# 任务 ", "# 续派（任务 ")
NON_LEAD_USER = ("<bot_context", "[T3 Code: the agent in T3 thread ", "You are T3Bot,")


def is_bot_cwd(cwd):
    return isinstance(cwd, str) and "/userdata/bots/" in cwd.replace("\\", "/")
# 仅匹配诊断行的错误正文。源码、文档、测试夹具及成功命令的原始输出不作错误证据。
ENV_DIAGNOSTIC = re.compile(
    r"^\s*(?:(?:[\w./+-]+(?::\d+){0,2}|(?:Permission|Connection|Timeout|OS)Error|cause):\s+"
    r"|\[[\w-]+\]\s+(?:\[(?:ERROR|WARN)\]|连接失败)\s+)"
    r".*?(\bread-only file system\b|\boperation not permitted\b|\bpermission denied\b|"
    r"\bno local token\b|\bnot writable\b|\bsandbox (?:denied|blocked)\b|\bEACCES\b|"
    r"\bconnection refused\b|\b(?:request|connection|handshake operation) timed out\b|"
    r"\b(?:401 Unauthorized|403 Forbidden)\b)", re.I)
ENV_MESSAGE = re.compile(r"Request timed out|Connection refused|no local token|401 Unauthorized|403 Forbidden", re.I)
STARTUP_ERROR = re.compile(r"failed to (?:create session|initialize thread)|already has an active writer|"
                           r"Not a directory \(os error 20\)|failed to launch", re.I)


def _load_agy():
    p = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "agent-retro", "scripts", "agy_log.py")
    if not os.path.isfile(p):
        return None
    spec = importlib.util.spec_from_file_location("agy_log", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read_meta(run):
    meta = {}
    with open(os.path.join(run, "meta"), encoding="utf-8", errors="replace") as f:
        for line in f:
            k, _, v = line.rstrip("\n").partition("=")
            meta[k] = v
    return meta


def load():
    if not os.path.exists(LEDGER):
        return []
    with open(LEDGER, encoding="utf-8", errors="replace") as f:
        return [json.loads(l) for l in f if l.strip()]


@contextlib.contextmanager
def locked():
    """台账写操作的互斥锁：并行派发结束时的 auto 追加和 note 的整表改写不能交错，否则后写的会覆盖先写的。"""
    os.makedirs(STATE, exist_ok=True)
    with open(LEDGER + ".lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def save(recs):
    """整表改写：写临时文件再原子替换，读者只会看到旧表或新表，看不到写了一半的表。调用方须持有 locked()。"""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(LEDGER), prefix=".records.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for r in recs:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, LEDGER)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def branch_of(workdir):
    try:
        return subprocess.run(["git", "-C", workdir, "branch", "--show-current"],
                              capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        return ""


def task_of(r):
    """新记录有 task_id；旧记录按标签去掉 -r2 / -resume 等后缀归并。"""
    if r.get("task_id"):
        return r["task_id"]
    label = r.get("label") or r.get("task") or "?"
    return f"{r.get('date', '')[5:].replace('-', '')}-" + re.sub(r"-(r\d+|resume\d*)$", "", label)


def task_bucket(r):
    """Independent evaluations keep their own rounds under a shared task ID."""
    return task_of(r), r.get("stage") == "评估"


def rec_ts(r):
    """记录的本地时间戳：优先按 run 目录名前缀 YYYYMMDD-HHMMSS，否则按 date。"""
    m = RUN_TS.match(os.path.basename((r.get("run") or "").rstrip("/")))
    if m:
        try:
            return datetime.datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").timestamp()
        except ValueError:
            pass
    if r.get("date"):
        try:
            return datetime.datetime.fromisoformat(r["date"]).timestamp()
        except ValueError:
            pass
    return 0.0


def parse_since_ts(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def lead_label(r):
    cli = (r.get("lead_cli") or "").strip()
    mod = (r.get("lead_model") or "").strip()
    if cli and mod:
        return mod if mod.startswith(cli) else f"{cli}:{mod}"
    if mod or cli:
        return mod or cli
    return "claude（旧）"


def lead_of(rs):
    names = {lead_label(r) for r in rs}
    return names.pop() if len(names) == 1 else "混用"


def model_of(rs):
    names = {f"{r.get('model') or '?'}{'（试）' if r.get('model_src') == 'override' else ''}" for r in rs}
    return names.pop() if len(names) == 1 else "混用"


def cmd_auto(a):
    m = read_meta(a.run)
    rec = {
        "date": datetime.date.today().isoformat(),
        "run": os.path.basename(a.run.rstrip("/")),
        "task_id": m.get("task"), "stage": m.get("stage"), "deliver": m.get("deliver"),
        "origin": m.get("origin"),
        "lead_cli": m.get("lead_cli") or None, "lead_model": m.get("lead_model") or None,
        "cli": m.get("backend") or m.get("cli") or "codex", "model": m.get("model"),
        "model_src": m.get("model_src") or "default", "effort": m.get("effort"),
        "label": m.get("label"), "req": branch_of(m.get("workdir", ".")),
        "secs": int(m.get("secs") or 0), "exit": int(m.get("exit") or 0),
        "resume_of": m.get("resume_of") or None,
        "diffstat": m.get("diffstat") or None, "warn": m.get("warn") or None,
    }
    for k in ("exit_type", "parent_run", "parent_task", "review_base_ref", "review_base_sha"):
        if m.get(k):
            rec[k] = m[k]
    with locked(), open(LEDGER, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def cmd_note(a):
    with locked():
        _note(a)


VERDICTS = ("pass", "partial", "fail", "stop")
CAUSES = ("brief", "env", "capability", "right_stop")
GAPS = ("scope", "undecided", "fact", "external", "conflict")
LEVELS = ("低", "中", "高")
NOTE_HINT = ("--cause / --gap 只收枚举词，用于统计：--cause " + " | ".join(CAUSES) + "；--gap " + " | ".join(GAPS)
             + "。契约具体缺在哪写 --gap-detail \"…\"，其余情况写 --comment。")


def _note(a):
    name = os.path.basename(a.run.rstrip("/"))
    recs = load()
    for r in reversed(recs):
        if r.get("run") == name:
            if r.get("verdict") and a.verdict is None and a.missed is not None:
                if r.get("stage") not in REVIEW_STAGES:
                    a.note_parser.error("仅审查或评审轮可单独回填 --missed。")
                if any(value is not None for value in
                       (a.cause, a.gap, a.gap_detail, a.level, a.task, a.accepted, a.rejected)) or a.hand_fixed:
                    a.note_parser.error("回填 --missed 时只可附加 --comment，改评定请完整填写 --verdict 等字段。")
                r["missed"] = a.missed
                if a.comment:
                    r["comment"] = "；".join(filter(None, (r.get("comment"), a.comment)))
                save(recs)
                return
            required = [f"--{k}" for k in ("verdict", "level", "task", "comment") if getattr(a, k) is None]
            if required:
                a.note_parser.error("the following arguments are required: " + ", ".join(required))
            if a.verdict != "pass" and not a.cause and r.get("stage") not in REVIEW_STAGES:
                raise SystemExit(f"verdict={a.verdict} 时要填 --cause。" + NOTE_HINT)
            if a.cause in ("brief", "right_stop") and not a.gap:
                raise SystemExit(f"cause={a.cause} 时要填 --gap。" + NOTE_HINT)
            r.update(verdict=a.verdict, cause=a.cause, gap=a.gap, gap_detail=a.gap_detail or None,
                     hand_fixed=a.hand_fixed, level=a.level, task=a.task, comment=a.comment)
            for k in ("accepted", "rejected", "missed"):
                if getattr(a, k) is not None:
                    r[k] = getattr(a, k)
            save(recs)
            return
    raise SystemExit(f"台账里没有 run={name}（dispatch 未自动记录？）")


def note_template(run, stage):
    """填好 run 路径的 note 命令模板，尖括号处由 Lead 替换。"""
    head = f'{shlex.quote(os.path.realpath(__file__))} note {shlex.quote(run)}'
    if stage in REVIEW_STAGES:
        return (head + " --verdict <pass|partial|fail> --accepted <N> --rejected <N> [--missed <N>] --level <低|中|高>"
                ' --task "…" --comment "…"')
    return (head + " --verdict <pass|partial|fail|stop> [--cause <" + "|".join(CAUSES) + ">]"
            " [--gap <" + "|".join(GAPS) + '> --gap-detail "…"] [--hand-fixed] --level <低|中|高>'
            ' --task "…" --comment "…"')


def find(run):
    name = os.path.basename(run.rstrip("/"))
    return next((r for r in reversed(load()) if r.get("run") == name), None)


def cmd_scored(a):
    """dispatch.sh 续派 / 返工前调用：上一轮没记评定就拒绝（退出码 3），并给出补记命令。"""
    name = os.path.basename(a.run.rstrip("/"))
    rows = [r for r in load() if r.get("run")]
    by_run = {r["run"]: r for r in rows}
    r = by_run.get(name)
    strict = getattr(a, "strict", False)
    if r is None:
        if strict:
            raise SystemExit(f"台账里没有 {name}，请先补记或明确设置 ALLOW_UNSCORED=1。")
        print(f"提示：台账里没有 {os.path.basename(a.run.rstrip('/'))}（自动记录失败？），不拦截", file=sys.stderr)
        return
    if r.get("verdict"):
        return
    if not strict:
        if covered_nested_run(r, by_run):
            return
        if startup_without_artifact(r) and r.get("stage") not in REVIEW_STAGES:
            same_task = sorted((other for other in rows if other.get("stage") not in REVIEW_STAGES
                                and task_bucket(other) == task_bucket(r)), key=rec_ts)
            effective = latest_review_round(same_task)
            if effective.get("verdict") and effective.get("exit") == 0 and (
                    rec_ts(effective) + effective.get("secs", 0) > rec_ts(r) + r.get("secs", 0)):
                return
    print(f"上一轮 {r['run']} 还没记评定。停下、超时的轮次也要记（通常是 --verdict stop 加原因），"
          "否则复盘看不到它为什么停。先补记再续派：\n  " + note_template(os.path.join(RUNS, r["run"]), r.get("stage"))
          + "\n确实要先派、稍后补记，加 ALLOW_UNSCORED=1。", file=sys.stderr)
    raise SystemExit(3)


def cmd_note_cmd(a):
    r = find(a.run)
    print(note_template(a.run, (r or {}).get("stage")))


def covered_nested_run(r, by_run):
    """只按明确的 run 关系找已复核祖先，避免误消同名任务；容忍旧行和不完整的链。"""
    seen = {r["run"]}
    current = r
    while current.get("parent_run") and current["parent_run"] not in seen:
        parent = by_run.get(current["parent_run"])
        if not parent or (current.get("parent_task") and current["parent_task"] != task_of(parent)):
            break
        if parent.get("verdict"):
            return True
        seen.add(parent["run"])
        current = parent
    return False


def startup_without_artifact(r):
    if r.get("exit") in (None, 0, 124) or r.get("diffstat"):
        return False
    run = os.path.join(RUNS, r["run"])
    final = os.path.join(run, "final.md")
    if os.path.isfile(final) and os.path.getsize(final):
        return False
    if r.get("exit_type"):
        return r["exit_type"] == "startup_failure"
    # 旧记录没有 exit_type，要求有明确启动诊断，避免吞掉执行中途失败。
    try:
        with open(os.path.join(run, "stderr.log"), encoding="utf-8", errors="replace") as f:
            return bool(STARTUP_ERROR.search(f.read()))
    except FileNotFoundError:
        return False


def latest_review_round(rows):
    """成功完成时间覆盖了空产出的启动失败时，复核以有效轮次为准。"""
    finished = max((rec_ts(r) + r.get("secs", 0) for r in rows if r.get("exit") == 0),
                   default=float("-inf"))
    return next(r for r in reversed(rows) if r.get("verdict") or finished <= rec_ts(r) + r.get("secs", 0)
                or not startup_without_artifact(r))


class LedgerParser(argparse.ArgumentParser):
    def error(self, message):
        if any(k in message for k in ("--cause", "--gap", "--verdict", "--level")):
            message += "\n" + NOTE_HINT
        super().error(message)


def cmd_stats(a):
    # 先按任务聚合全部记录，再按任务首轮时间过滤：否则跨天任务只剩后几轮，会被误算成一次通过。
    since_ts = parse_since_ts(a.since)
    recs = [r for r in load() if r.get("run")]
    by_run = {r["run"]: r for r in recs}
    tasks = collections.OrderedDict()
    reviews = []
    for r in recs:
        if r.get("stage") in REVIEW_STAGES:
            if rec_ts(r) >= since_ts:
                reviews.append(r)
        else:
            tasks.setdefault(task_bucket(r), []).append(r)
    for rs in tasks.values():
        rs.sort(key=rec_ts)
    tasks = {t: rs for t, rs in tasks.items() if rec_ts(rs[0]) >= since_ts}
    reviewed = {task_of(r) for r in reviews if r.get("stage") == "审查" and not startup_without_artifact(r)}

    def group(tid, rs):
        # 侦察续派成施工的任务算施工。
        stage = "施工" if any(r.get("stage") == "施工" for r in rs) else rs[0].get("stage") or "?"
        g = f"{rs[0].get('origin') or '?'} · {stage}"
        if tid in reviewed and stage != "评估":
            g += " · 审查过"
        if getattr(a, "by_lead", False):
            g += f" · Lead={lead_of(rs)}"
        if a.by_model:
            g += f" · {model_of(rs)}"
        return g

    rows = collections.defaultdict(collections.Counter)
    causes = collections.defaultdict(collections.Counter)
    lead_rows = collections.defaultdict(collections.Counter)
    lead_causes = collections.defaultdict(collections.Counter)
    gaps = collections.Counter()
    unscored = []
    for (tid, _), rs in tasks.items():
        last = latest_review_round(rs)
        if not last.get("verdict"):
            if not covered_nested_run(last, by_run):
                unscored.append(tid)
            continue
        g = group(tid, rs)
        lg = lead_of(rs)
        onepass = len(rs) == 1 and last["verdict"] == "pass" and not last.get("hand_fixed")
        for c in (rows[g], lead_rows[lg]):
            c["任务"] += 1
            c["派发轮次"] += len(rs)
            c["秒"] += sum(r.get("secs", 0) for r in rs)
            c["一次通过"] += onepass
            if not any(r.get("cause") == "env" for r in rs):
                c["非env任务"] += 1
                c["非env一次通过"] += onepass
            if last["verdict"] == "pass":
                c["最终通过"] += 1
            if any(r.get("hand_fixed") for r in rs):
                c["手修"] += 1
        for r in rs:
            if r.get("cause"):
                causes[g][r["cause"]] += 1
                lead_causes[lg][r["cause"]] += 1
            if r.get("gap"):
                gaps[r["gap"]] += 1

    print(f"口径：同一 task 的多轮派发按首轮时间聚合，评估轮单独聚合；一次通过 = 只派一轮、pass 且没手修。since={a.since}")
    for g, c in sorted(rows.items()):
        n = c["任务"]
        extra = f"（剔除 env 后 {c['非env一次通过']}/{c['非env任务']}）" if (a.by_model or getattr(a, "by_lead", False)) else ""
        print(f"- {g}：任务 {n}，一次通过 {c['一次通过']}/{n}{extra}，最终通过 {c['最终通过']}/{n}，"
              f"平均轮次 {c['派发轮次'] / n:.1f}，手修 {c['手修']}，平均耗时 {c['秒'] // n}s，"
              f"非通过原因 {dict(causes[g]) or '无'}")
    if len(lead_rows) > 1 or getattr(a, "by_lead", False):
        print("- 按 Lead 汇总：")
        for lg, c in sorted(lead_rows.items()):
            n = c["任务"]
            print(f"  · {lg}：任务 {n}，一次通过 {c['一次通过']}/{n}，最终通过 {c['最终通过']}/{n}，"
                  f"平均轮次 {c['派发轮次'] / n:.1f}，手修 {c['手修']}，非通过原因 {dict(lead_causes[lg]) or '无'}")
    if gaps:
        print(f"- 契约缺口分布：{dict(gaps.most_common())}")
    byrev = collections.defaultdict(collections.Counter)
    for r in reviews:
        if not r.get("verdict"):
            if not covered_nested_run(r, by_run):
                unscored.append(r["run"])
            continue
        rk = (r["stage"], model_of([r]) + (f" · Lead={lead_of([r])}" if getattr(a, "by_lead", False) else ""))
        c = byrev[rk]
        c["轮"] += 1; c["秒"] += r.get("secs", 0)
        c["有发现"] += (r.get("accepted") or 0) > 0
        for k in ("accepted", "rejected", "missed"):
            c[k] += r.get(k) or 0
    for (stage, m), c in sorted(byrev.items()):
        total = c["accepted"] + c["rejected"]
        rate = f"{c['accepted'] / total:.0%}" if total else "-"
        print(f"- {stage} · {m}：{c['轮']} 轮，有采纳的 {c['有发现']} 轮；意见 {total} 条，采纳 {c['accepted']}、驳回 {c['rejected']}"
              f"（采纳率 {rate}），漏报 {c['missed']}，平均耗时 {c['秒'] // c['轮']}s")
    if unscored:
        print(f"- 未复核记账：{', '.join(unscored)}")


def command_env_error(item):
    if item.get("exit_code") in (124, "124"):
        return "命令超时 (exit=124)"
    output = item.get("aggregated_output") or ""
    for line in output.splitlines():
        hit = ENV_DIAGNOSTIC.match(line)
        if hit:
            return hit[1]
    # 识别 CLI 输出的顶层失败对象，跳过历史日志行中的嵌套错误和孤立的 message 字段。
    decoder = json.JSONDecoder()
    for start in re.finditer(r"^\{", output, re.M):
        try:
            obj, _ = decoder.raw_decode(output, start.start())
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        err = obj.get("error")
        if obj.get("status") == "error" and isinstance(err, dict):
            msg = err.get("message")
            if isinstance(msg, str) and ENV_MESSAGE.fullmatch(msg):
                return msg
    return None


def is_dispatch_timeout(record):
    return record.get("exit_type") == "timeout" or record.get("exit") in (124, "124")


def run_events(run, *, record=None):
    """读一次派发的事件（codex 的 jsonl、agy 的 json 或 claude 的 json）：token 用量、命令数、失败命令、环境类失败样例。"""
    out = {"in": 0, "cached": 0, "out": 0, "cmds": 0, "fail": 0, "env": 0, "env_samples": []}
    run_dir = os.path.join(RUNS, run)
    try:
        meta = read_meta(run_dir)
    except FileNotFoundError:
        meta = {}
    if is_dispatch_timeout(meta) or (record and is_dispatch_timeout(record)):
        out["env"] = 1
        out["env_samples"].append("派发超时 (exit=124)")
    path = os.path.join(run_dir, "events.jsonl")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read().strip()
    except FileNotFoundError:
        return out if out["env"] else None
    if not text:
        return out
    o = None
    for chunk in [text] + text.splitlines()[::-1]:
        try:
            c = json.loads(chunk)
        except ValueError:
            continue
        if isinstance(c, dict) and "usage" in c and ("conversation_id" in c or "session_id" in c):
            o = c
            break
    # agy -p --output-format json：input_tokens 不含 cache_read_tokens
    if isinstance(o, dict) and "conversation_id" in o:
        u = o.get("usage") or {}
        out["cached"] = u.get("cache_read_tokens", 0)
        out["in"] = u.get("input_tokens", 0) + out["cached"]
        out["out"] = u.get("output_tokens", 0)
        return out
    # claude -p --output-format json：input_tokens 不含 cache_read / cache_creation
    if isinstance(o, dict) and "session_id" in o:
        u = o.get("usage") or {}
        out["cached"] = u.get("cache_read_input_tokens", 0)
        out["in"] = u.get("input_tokens", 0) + out["cached"] + u.get("cache_creation_input_tokens", 0)
        out["out"] = u.get("output_tokens", 0)
        return out
    for line in text.splitlines():
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if not isinstance(o, dict):
            continue
        if o.get("type") == "turn.completed":
            u = o.get("usage") or {}
            out["in"] += u.get("input_tokens", 0); out["cached"] += u.get("cached_input_tokens", 0)
            out["out"] += u.get("output_tokens", 0)
        it = o.get("item") or {}
        if o.get("type") == "item.completed" and it.get("type") == "command_execution":
            out["cmds"] += 1
            if str(it.get("exit_code")) not in ("0", "None"):
                out["fail"] += 1
                error = command_env_error(it)
                if error:
                    out["env"] += 1
                    if len(out["env_samples"]) < 2:
                        out["env_samples"].append(error)
    return out


def delegated_ids():
    """收集由 dispatch.sh 派出的无头子会话 ID，统计主会话时不重复计入。"""
    found = {"codex": set(), "agy": set(), "claude": set()}
    if not os.path.isdir(RUNS):
        return found
    for name in os.listdir(RUNS):
        run = os.path.join(RUNS, name)
        if not os.path.isdir(run):
            continue
        try:
            m = read_meta(run)
        except OSError:
            m = {}
        b = m.get("backend") or "codex"
        if b in found and m.get("thread"):
            found[b].add(m["thread"])
        ev_p = os.path.join(run, "events.jsonl")
        if not os.path.isfile(ev_p):
            continue
        try:
            with open(ev_p, encoding="utf-8", errors="replace") as f:
                first = f.readline()
                try:
                    ev = json.loads(first)
                except ValueError:
                    ev = json.loads(first + f.read()) if (b in ("agy", "claude") or "-agy-" in name or "-claude-" in name) else None
            if isinstance(ev, dict):
                if ev.get("type") == "thread.started" and ev.get("thread_id"):
                    found["codex"].add(ev["thread_id"])
                if ev.get("conversation_id"):
                    found["agy"].add(ev["conversation_id"])
                if ev.get("session_id"):
                    found["claude"].add(ev["session_id"])
        except Exception:
            continue
    return found


def configured_agy_brains(extra=None):
    """合并 agent-lead.json、agent-retro.json 以及本机 T3 userdata 下的 agy brain 目录。"""
    dirs = list(extra) if extra else []
    for fn, env_k in (("agent-lead.json", "AGENT_LEAD_CONFIG"), ("agent-retro.json", "AGENT_RETRO_CONFIG")):
        p = os.path.expanduser(os.environ.get(env_k) or os.path.join(RSTACK_HOME, "config", fn))
        if os.path.isfile(p):
            try:
                v = json.load(open(p, encoding="utf-8")).get("agy_brain_dirs") or []
                dirs += [v] if isinstance(v, str) else (v if isinstance(v, list) else [])
            except Exception:
                pass
    t3_ud = os.environ.get("T3_USERDATA") or os.path.join(os.environ.get("T3CODE_HOME") or "~/.t3", "userdata")
    dirs.append(os.path.join(t3_ud, "providers", "antigravity", "*", "antigravity-acp", "brain"))
    return [x for x in dirs if isinstance(x, str) and x]


def _parse_iso_ts(s):
    if not isinstance(s, str) or not s:
        return None
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def main_session_tokens(since, until=None, agy_extra=None):
    """三家宿主（Claude Code / Codex / agy）主会话的 token 用量，排除子代理与 dispatch.sh 派发会话。"""
    since_ts = since if isinstance(since, (int, float)) else parse_since_ts(since)
    until_ts = float("inf") if until is None else (until if isinstance(until, (int, float)) else parse_since_ts(until))
    delegated = delegated_ids()
    by_host = {h: collections.Counter() for h in ("claude", "codex", "agy")}
    by_model = collections.defaultdict(collections.Counter)

    # 1. Claude Code 主会话
    claude_projects = os.path.join(os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"), "projects")
    for root, _, files in os.walk(claude_projects):
        if os.path.basename(root) == "subagents":
            continue
        for fn in files:
            if not fn.endswith(".jsonl"):
                continue
            p = os.path.join(root, fn)
            try:
                if os.path.getmtime(p) < since_ts:
                    continue
            except OSError:
                continue
            sid = fn[:-6]
            if sid in delegated["claude"]:
                continue
            seen = set()
            skip_file = False
            for line in open(p, encoding="utf-8", errors="replace"):
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if is_bot_cwd(o.get("cwd")):
                    skip_file = True
                    break
                if o.get("type") == "user":
                    if o.get("entrypoint") == "sdk-cli":
                        skip_file = True
                        break
                    if not seen and not o.get("isMeta"):
                        mc = (o.get("message") or {}).get("content")
                        ut = mc if isinstance(mc, str) else " ".join(b.get("text", "") for b in (mc or []) if isinstance(b, dict) and b.get("type") == "text")
                        if ut.lstrip().startswith(NON_LEAD_USER):
                            skip_file = True
                            break
                if o.get("isSidechain") or o.get("type") != "assistant":
                    continue
                x = _parse_iso_ts(o.get("timestamp"))
                if x is None or not (since_ts <= x < until_ts):
                    continue
                m = o.get("message") or {}
                u = m.get("usage")
                if not u or m.get("id") in seen:
                    continue
                seen.add(m.get("id"))
                tin = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                tcached = u.get("cache_read_input_tokens", 0)
                tout = u.get("output_tokens", 0)
                by_host["claude"]["in"] += tin; by_host["claude"]["cached"] += tcached; by_host["claude"]["out"] += tout
                mod = m.get("model") or "claude"
                by_model[mod]["in"] += tin; by_model[mod]["cached"] += tcached; by_model[mod]["out"] += tout
            if seen and not skip_file:
                by_host["claude"]["sessions"] += 1

    # 2. Codex 交互式主会话（排除 codex exec 无头调用与子代理）
    codex_home = os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")
    for pat in ("sessions/**/rollout-*.jsonl", "archived_sessions/rollout-*.jsonl"):
        for p in glob.glob(os.path.join(glob.escape(codex_home), pat), recursive=True):
            try:
                if os.path.getmtime(p) < since_ts:
                    continue
            except OSError:
                continue
            counted = False
            skip_file = False
            cur_model = "codex"
            seen_totals = set()
            for line in open(p, encoding="utf-8", errors="replace"):
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                pl = o.get("payload") or {}
                if o.get("type") == "session_meta":
                    sid = pl.get("id") or pl.get("session_id") or ""
                    src = pl.get("source")
                    if (sid in delegated["codex"] or src == "exec" or pl.get("parent_thread_id")
                            or is_bot_cwd(pl.get("cwd")) or (isinstance(src, dict) and "subagent" in src)):
                        skip_file = True
                        break
                    if pl.get("model"):
                        cur_model = pl["model"]
                elif o.get("type") == "response_item" and (pl.get("type") == "message" and pl.get("role") == "user") and not counted:
                    mc = pl.get("content")
                    ut = mc if isinstance(mc, str) else " ".join(b.get("text", "") for b in (mc or []) if isinstance(b, dict))
                    if ut.lstrip().startswith(NON_LEAD_USER):
                        skip_file = True
                        break
                elif o.get("type") == "turn_context" and pl.get("model"):
                    cur_model = pl["model"]
                elif o.get("type") == "event_msg" and pl.get("type") == "token_count":
                    x = _parse_iso_ts(o.get("timestamp"))
                    info = pl.get("info") if isinstance(pl.get("info"), dict) else {}
                    tot = info.get("total_token_usage") if isinstance(info.get("total_token_usage"), dict) else {}
                    last = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else {}
                    sig = (tot.get("input_tokens"), tot.get("output_tokens"))
                    if sig != (None, None):
                        if sig in seen_totals:
                            continue
                        seen_totals.add(sig)
                    if x is None or not (since_ts <= x < until_ts) or not last:
                        continue
                    tin = last.get("input_tokens", 0)
                    tcached = last.get("cached_input_tokens", 0)
                    tout = last.get("output_tokens", 0)
                    by_host["codex"]["in"] += tin; by_host["codex"]["cached"] += tcached; by_host["codex"]["out"] += tout
                    by_model[cur_model]["in"] += tin; by_model[cur_model]["cached"] += tcached; by_model[cur_model]["out"] += tout
                    counted = True
            if counted and not skip_file:
                by_host["codex"]["sessions"] += 1

    # 3. Antigravity（agy）主会话（排除子代理与 dispatch.sh 派发会话）
    agy = _load_agy()
    if agy is not None:
        for brain in agy.brain_dirs(configured_agy_brains(agy_extra)):
            meta = agy.summaries(brain)
            for cid, p in agy.conversations(brain):
                try:
                    if os.path.getmtime(p) < since_ts:
                        continue
                except OSError:
                    continue
                m_info = meta.get(cid) or {}
                if cid in delegated["agy"] or m_info.get("depth", 0) > 0 or any(is_bot_cwd(w) for w in m_info.get("workspaces") or ()):
                    continue
                counted = False
                skip_file = False
                seen_steps = set()
                for line in open(p, encoding="utf-8", errors="replace"):
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(o, dict):
                        continue
                    if o.get("type") == "USER_INPUT" and o.get("source") == "USER_EXPLICIT" and not counted:
                        ut = agy.user_text(o.get("content"))
                        if ut.startswith(NON_LEAD_USER) or (ut.startswith(DISPATCH_HEAD) and "派发时的工作区快照" in ut[:600]):
                            skip_file = True
                            break
                    if o.get("type") != "PLANNER_RESPONSE":
                        continue
                    step = o.get("step_index")
                    if step is not None:
                        if step in seen_steps:
                            continue
                        seen_steps.add(step)
                    x = agy.ts(o)
                    if x is None or not (since_ts <= x < until_ts):
                        continue
                    tcached = o.get("cache_read_tokens", 0) or 0
                    tin = (o.get("input_tokens", 0) or 0) + tcached
                    tout = o.get("output_tokens", 0) or 0
                    if not (tin or tout):
                        continue
                    by_host["agy"]["in"] += tin; by_host["agy"]["cached"] += tcached; by_host["agy"]["out"] += tout
                    mod = o.get("model") or "agy"
                    by_model[mod]["in"] += tin; by_model[mod]["cached"] += tcached; by_model[mod]["out"] += tout
                    counted = True
                if counted and not skip_file:
                    by_host["agy"]["sessions"] += 1

    tot = collections.Counter()
    for h, c in by_host.items():
        for k in ("sessions", "in", "cached", "out"):
            tot[k] += c[k]
    return {
        "sessions": tot["sessions"], "in": tot["in"], "cached": tot["cached"], "out": tot["out"],
        "by_host": {h: dict(c) for h, c in by_host.items() if c["sessions"] or c["in"]},
        "by_model": {m: dict(c) for m, c in sorted(by_model.items(), key=lambda kv: -kv[1]["in"])},
    }


def _overlapped(intervals, threshold):
    """按开始时间扫一遍：只需看此前最晚结束、此后最早开始的合格区间。"""
    eligible = [(start, end, i) for start, end, i in intervals if end - start > threshold]
    found = set()
    latest_end = float("-inf")
    for j, (start, end, i) in enumerate(eligible):
        if latest_end - start > threshold or (j + 1 < len(eligible) and end - eligible[j + 1][0] > threshold):
            found.add(i)
        latest_end = max(latest_end, end)
    return found


def _concurrency(intervals, records):
    edges = collections.Counter()
    by_req = collections.defaultdict(list)
    total = 0
    for start, end, i in intervals:
        edges[start] += 1
        edges[end] -= 1
        total += records[i]["secs"]
        if records[i].get("req"):
            by_req[records[i]["req"]].append((start, end, i))
    active = peak = busy = parallel = 0
    previous = None
    for t, delta in sorted(edges.items()):
        if active:
            busy += t - previous
        if active >= 2:
            parallel += t - previous
        active += delta
        peak = max(peak, active)
        previous = t
    return {
        "runs": len(intervals), "overlapped_runs": len(_overlapped(intervals, 2)),
        "same_req_overlapped_runs": sum(len(_overlapped(group, 2)) for group in by_req.values()),
        "effective_concurrency": round(total / busy, 2) if busy else None,
        "parallel_time_share": round(parallel / busy, 3) if busy else None,
        "peak": peak,
    }


def _changed_areas(run):
    def read(name):
        try:
            with open(os.path.join(RUNS, run, name), encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return None

    def patches(text):
        return {part.split("\n", 1)[0]: part for part in re.split(r"(?m)^diff --git ", text)[1:]}

    paths = []
    base_status, after_status = read("base.status"), read("after.status")
    if base_status is not None and after_status is not None:
        for line in set(after_status.splitlines()) - set(base_status.splitlines()):
            if len(line) > 3 and line[2] == " ":
                paths.extend(line[3:].split(" -> ") if "R" in line[:2] or "C" in line[:2] else [line[3:]])
    base_diff, after_diff = read("base.diff"), read("after.diff")
    if base_diff is not None and after_diff is not None:
        base_patches = patches(base_diff)
        for header, body in patches(after_diff).items():
            if base_patches.get(header) == body:
                continue
            # Git leaves spaces unquoted in diff headers. The second path starts at the b/ prefix.
            left, sep, right = header.partition(" b/")
            if sep and left.startswith("a/"):
                paths.extend((left[2:], right))
            else:
                try:
                    paths.extend(p[2:] for p in shlex.split(header) if p.startswith(("a/", "b/")))
                except ValueError:
                    continue
    areas = set()
    for path in paths:
        parts = path.strip('"').split("/")
        if len(parts) > 1 and parts[0] not in ("", ".", ".."):
            areas.add("/".join(parts[:2]) if parts[0] in ("apps", "packages") and len(parts) > 2 else parts[0])
    return sorted(areas)


def parallelism_report(window_runs):
    records = sorted(
        (r for r in window_runs if r.get("run")
         and not (r.get("label") or "").startswith("smoke")
         and isinstance(r.get("secs"), (int, float)) and not isinstance(r["secs"], bool)
         and 0 < r["secs"] and math.isfinite(r["secs"])),
        key=rec_ts,
    )
    stages = ("侦察", "施工")
    by_stage = collections.defaultdict(list, {stage: [] for stage in stages})
    by_lead = collections.defaultdict(lambda: {stage: [] for stage in stages})
    serial_groups = collections.defaultdict(list)
    intervals = []
    for i, r in enumerate(records):
        start = rec_ts(r)
        item = (start, start + r["secs"], i)
        intervals.append(item)
        stage = r.get("stage")
        if stage:
            by_stage[stage].append(item)
        if stage in stages:
            by_lead[lead_label(r)][stage].append(item)
        if r.get("req"):
            serial_groups[("req", r["req"])].append(item)
        workdir = r.get("workdir")
        if not workdir:
            try:
                workdir = read_meta(os.path.join(RUNS, r["run"])).get("workdir")
            except OSError:
                pass
        if workdir:
            day = datetime.datetime.fromtimestamp(start).date()
            serial_groups[("workdir", day, os.path.normpath(workdir))].append(item)

    pairs = {}
    for (match, *_), group in serial_groups.items():
        for (_, end, i), (start, _, j) in zip(group, group[1:]):
            first, second = records[i], records[j]
            gap = start - end
            if (first.get("stage") == second.get("stage") == "施工" and 0 <= gap <= 600
                    and not second.get("resume_of") and task_of(first) != task_of(second)):
                first_req, second_req = first.get("req") or None, second.get("req") or None
                sample = dict(req=first_req if first_req == second_req else None,
                              first_req=first_req, second_req=second_req, match=match, lead=lead_of([first, second]),
                              first_run=first["run"], second_run=second["run"],
                              first_secs=first["secs"], second_secs=second["secs"], gap_secs=gap)
                if match == "req" or (i, j) not in pairs:
                    pairs[i, j] = sample

    def solo(stage, minimum):
        overlapped = _overlapped(by_stage[stage], 0)
        for _, _, i in sorted(by_stage[stage], key=lambda item: -records[item[2]]["secs"]):
            r = records[i]
            if i not in overlapped and r["secs"] >= minimum:
                yield r, dict(run=r["run"], task=task_of(r), lead=lead_label(r), secs=r["secs"])

    long_recon = [dict(sample, label=r.get("label"), verdict=r.get("verdict"))
                  for r, sample in solo("侦察", 300)][:8]
    wide_exec = []
    for r, sample in solo("施工", 600):
        areas = _changed_areas(r["run"])
        if len(areas) >= 2:
            wide_exec.append(dict(sample, areas=areas))
            if len(wide_exec) == 8:
                break
    return {
        "all": _concurrency(intervals, records),
        "by_stage": {k: _concurrency(v, records) for k, v in sorted(by_stage.items())},
        "by_lead": {lead: {k: _concurrency(v, records) for k, v in groups.items()}
                    for lead, groups in sorted(by_lead.items())},
        "serial_candidates": {
            "long_solo_recon": long_recon, "serial_multi_exec": [pairs[k] for k in sorted(pairs)[:8]],
            "wide_solo_exec": wide_exec,
        },
    }


def cmd_efficiency(a):
    since_ts = parse_since_ts(a.since)
    recs = [r for r in load() if r.get("run") and rec_ts(r) >= since_ts
            and not (r.get("label") or "").startswith("smoke")]
    rows = collections.defaultdict(collections.Counter)
    slow = []
    disp = collections.Counter()
    for r in recs:
        ev = run_events(r["run"], record=r)
        if not ev:
            continue
        g = r.get("stage") or "?"
        c = rows[g]
        c["轮"] += 1; c["秒"] += r.get("secs", 0); c["命令"] += ev["cmds"]; c["失败"] += ev["fail"]; c["环境失败"] += ev["env"]
        if r.get("cause"):
            c["因:" + r["cause"]] += 1
        for k in ("in", "cached", "out"):
            disp[k] += ev[k]
        slow.append((r.get("secs", 0), r["run"], ev, r.get("cause")))
    print(f"口径：since={a.since}，按派发轮次（不含 smoke）；环境失败含派发超时和失败命令的环境诊断。")
    for g, c in sorted(rows.items()):
        n = c["轮"]
        causes = {k[2:]: v for k, v in c.items() if k.startswith("因:")}
        print(f"- {g}：{n} 轮，平均 {c['秒'] // n}s，平均命令 {c['命令'] / n:.0f}，失败命令 {c['失败']}，环境/超时 {c['环境失败']}，"
              f"复核原因 {causes or '无'}")
    print("- 最慢 5 轮（秒 / run / 命令 / 失败 / 环境类 / 复核原因 / 环境样例）：")
    for secs, run, ev, cause in sorted(slow, key=lambda x: x[0], reverse=True)[:5]:
        print(f"  {secs}s {run} 命令 {ev['cmds']} 失败 {ev['fail']} 环境 {ev['env']} {cause or '-'} {ev['env_samples']}")
    m = main_session_tokens(since_ts)
    tot_in = m["in"] + disp["in"]
    if tot_in:
        hosts = "、".join(f"{h} {c.get('sessions', 0)} 会话/{c.get('in', 0) / 1e6:.1f}M" for h, c in m["by_host"].items())
        print(f"- token：主会话（共 {m['sessions']} 个会话：{hosts or '无'}）输入 {m['in'] / 1e6:.1f}M（缓存 {m['cached'] / 1e6:.1f}M）输出 {m['out'] / 1e6:.2f}M；"
              f"派发（codex / agy / claude）输入 {disp['in'] / 1e6:.1f}M（缓存 {disp['cached'] / 1e6:.1f}M）输出 {disp['out'] / 1e6:.2f}M；"
              f"派发占总输入 {disp['in'] / tot_in:.0%}")
    else:
        print("- token：无数据")
    print("  注：各模型单价不同，比例只看工作量分布；主会话已排除子代理与 dispatch.sh 派出的无头会话。")
    parallelism = parallelism_report(recs)
    print("- 并行度（侦察 / 施工，含按 Lead 拆分）：")
    for label, groups in [("全体", parallelism["by_stage"]), *parallelism["by_lead"].items()]:
        parts = []
        for stage in ("侦察", "施工"):
            d = groups[stage]
            concurrency = d["effective_concurrency"]
            share = d["parallel_time_share"]
            parts.append(f"{stage} {d['overlapped_runs']}/{d['runs']} 轮重叠，并发 "
                         f"{concurrency if concurrency is not None else '-'}，"
                         f"并行时占 {format(share, '.1%') if share is not None else '-'}，峰值 {d['peak']}")
        print(f"  {label}：" + "；".join(parts))


def retro_report(since_ts, until_ts, agy_extra=None):
    """供 agent-retro/scripts/scan.py 调用：汇总 [since_ts, until_ts) 内的委派效果、按 Lead 模型对比与执行效率。

    任务按首轮落在本期归入本期，只看期末之前的轮次：下期的返工不回写本期，同一窗口重算结果不变。
    往期首派、本期又有轮次的任务单列为 reopened，否则跨期返工哪一期都不计，一次通过率会偏高。
    """
    recs = [r for r in load() if r.get("run")
            and not (r.get("label") or "").startswith("smoke") and rec_ts(r) < until_ts]
    by_run = {r["run"]: r for r in recs}
    tasks_all = collections.OrderedDict()
    reviews = []
    window_runs = []
    for r in recs:
        x = rec_ts(r)
        if since_ts <= x:
            window_runs.append(r)
        if r.get("stage") in REVIEW_STAGES:
            if since_ts <= x:
                reviews.append(r)
        else:
            tasks_all.setdefault(task_bucket(r), []).append(r)
    for rs in tasks_all.values():
        rs.sort(key=rec_ts)  # 台账按结束顺序追加；按开始时间排，首轮和末轮才稳定
    tasks = {t: rs for t, rs in tasks_all.items() if since_ts <= rec_ts(rs[0])}
    reopened = {t: rs for t, rs in tasks_all.items()
                if rec_ts(rs[0]) < since_ts and any(since_ts <= rec_ts(r) for r in rs)}
    reviewed = {task_of(r) for r in recs if r.get("stage") == "审查" and not startup_without_artifact(r)}

    def _agg(bucket_map):
        out = {}
        for k, items in sorted(bucket_map.items()):
            n = len(items)
            if not n:  # 本期没有已评任务时走调用方的默认值，不除零
                continue
            causes = collections.Counter(r["cause"] for rs, _ in items for r in rs if r.get("cause"))
            out[k] = {
                "tasks": n,
                "rounds": sum(len(rs) for rs, _ in items),
                "mean_rounds": round(sum(len(rs) for rs, _ in items) / n, 2),
                "one_pass": sum(len(rs) == 1 and last["verdict"] == "pass" and not last.get("hand_fixed") for rs, last in items),
                "final_pass": sum(last["verdict"] == "pass" for _, last in items),
                "hand_fixed": sum(any(r.get("hand_fixed") for r in rs) for rs, _ in items),
                "mean_secs": round(sum(r.get("secs", 0) for rs, _ in items for r in rs) / n),
                "causes": dict(causes.most_common()),
            }
        return out

    by_stage_items = collections.defaultdict(list)
    by_lead_items = collections.defaultdict(list)
    all_scored = []
    unscored = []
    gaps = collections.Counter()
    for (tid, _), rs in tasks.items():
        last = latest_review_round(rs)
        if not last.get("verdict"):
            if not covered_nested_run(last, by_run):
                unscored.append(tid)
            continue
        all_scored.append((rs, last))
        st = "施工" if any(r.get("stage") == "施工" for r in rs) else (rs[0].get("stage") or "?")
        if tid in reviewed and st == "施工":
            st += "·审查过"
        by_stage_items[st].append((rs, last))
        by_lead_items[lead_of(rs)].append((rs, last))
        for r in rs:
            if r.get("gap"):
                gaps[r["gap"]] += 1

    reopened_items = []
    reopened_causes = collections.Counter()
    reopened_gaps = collections.Counter()
    for (tid, _), rs in reopened.items():
        cur = [r for r in rs if since_ts <= rec_ts(r)]
        effective = latest_review_round(rs)
        if not effective.get("verdict") and not covered_nested_run(effective, by_run):
            unscored.append(tid)
        for r in cur:
            if r.get("cause"):
                reopened_causes[r["cause"]] += 1
            if r.get("gap"):
                reopened_gaps[r["gap"]] += 1
        reopened_items.append({
            "task": tid, "first_run": rs[0]["run"], "rounds_before": len(rs) - len(cur),
            "rounds_in_window": len(cur), "verdict": effective.get("verdict"),
            "hand_fixed": any(r.get("hand_fixed") for r in cur),
        })
    # 契约缺口明细：本期内各轮的 --gap-detail，复盘按它归纳「契约总在哪类地方缺」。
    gap_details = [{"task": tid, "run": r["run"], "gap": r.get("gap"), "detail": r["gap_detail"]}
                   for (tid, _), rs in list(tasks.items()) + list(reopened.items())
                   for r in rs if since_ts <= rec_ts(r) and r.get("gap_detail")]

    rev_buckets = collections.defaultdict(list)
    for r in reviews:
        if not r.get("verdict"):
            if not covered_nested_run(r, by_run):
                unscored.append(r["run"])
            continue
        rev_buckets[f"{r['stage']}·{model_of([r])}"].append(r)
    rev_out = {}
    for k, rs in sorted(rev_buckets.items()):
        acc = sum(r.get("accepted") or 0 for r in rs)
        rej = sum(r.get("rejected") or 0 for r in rs)
        tot = acc + rej
        rev_out[k] = {
            "rounds": len(rs),
            "with_accepted": sum((r.get("accepted") or 0) > 0 for r in rs),
            "accepted": acc, "rejected": rej,
            "accept_rate": round(acc / tot, 2) if tot else None,
            "missed": sum(r.get("missed") or 0 for r in rs),
            "mean_secs": round(sum(r.get("secs", 0) for r in rs) / len(rs)),
        }

    eff_stage = collections.defaultdict(collections.Counter)
    disp_tok = collections.Counter()
    slow = []
    for r in window_runs:
        ev = run_events(r["run"], record=r)
        if not ev:
            continue
        st = r.get("stage") or "?"
        c = eff_stage[st]
        c["runs"] += 1; c["secs"] += r.get("secs", 0); c["cmds"] += ev["cmds"]
        c["fail"] += ev["fail"]; c["env"] += ev["env"]
        for tk in ("in", "cached", "out"):
            disp_tok[tk] += ev[tk]
        slow.append({
            "run": r["run"], "stage": st, "lead": lead_label(r), "model": r.get("model") or "?",
            "secs": r.get("secs", 0), "cmds": ev["cmds"], "fail": ev["fail"],
            "env": ev["env"], "cause": r.get("cause"), "env_samples": ev["env_samples"],
        })
    slow.sort(key=lambda x: -x["secs"])
    main_tok = main_session_tokens(since_ts, until_ts, agy_extra=agy_extra)
    tot_in = main_tok["in"] + disp_tok["in"]

    overall = _agg({"all": all_scored}).get("all", {
        "tasks": 0, "rounds": 0, "mean_rounds": 0, "one_pass": 0, "final_pass": 0, "hand_fixed": 0, "mean_secs": 0, "causes": {}
    })
    return {
        "tasks_total": len(tasks),
        "scored_tasks": len(all_scored),
        "unscored": unscored,
        **overall,
        "gaps": dict(gaps.most_common()),
        "gap_details": gap_details,
        "by_stage": _agg(by_stage_items),
        "by_lead": _agg(by_lead_items),
        "reopened": {
            "tasks": len(reopened_items),
            "rounds": sum(x["rounds_in_window"] for x in reopened_items),
            "causes": dict(reopened_causes.most_common()),
            "gaps": dict(reopened_gaps.most_common()),
            "items": reopened_items,
        },
        "reviews": rev_out,
        "efficiency": {
            "runs": sum(c["runs"] for c in eff_stage.values()),
            "cmds": sum(c["cmds"] for c in eff_stage.values()),
            "failed_cmds": sum(c["fail"] for c in eff_stage.values()),
            "env_failures": sum(c["env"] for c in eff_stage.values()),
            "by_stage": {
                st: {
                    "runs": c["runs"], "mean_secs": round(c["secs"] / c["runs"]),
                    "mean_cmds": round(c["cmds"] / c["runs"], 1),
                    "failed_cmds": c["fail"], "env_failures": c["env"],
                }
                for st, c in sorted(eff_stage.items()) if c["runs"]
            },
            "slowest": slow[:5],
            "parallelism": parallelism_report(window_runs),
            "tokens": {
                "main_sessions": main_tok["sessions"],
                "main_in": main_tok["in"], "main_cached": main_tok["cached"], "main_out": main_tok["out"],
                "main_by_host": main_tok["by_host"],
                "dispatch_in": disp_tok["in"], "dispatch_cached": disp_tok["cached"], "dispatch_out": disp_tok["out"],
                "dispatch_input_share": round(disp_tok["in"] / tot_in, 3) if tot_in else None,
            },
        },
    }


def cmd_list(a):
    if a.last <= 0:
        return
    for r in load()[-a.last:]:
        print(json.dumps(r, ensure_ascii=False))


def nonnegative_int(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("必须为非负整数")
    return number


def main():
    p = LedgerParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("auto"); s.add_argument("run"); s.set_defaults(fn=cmd_auto)
    s = sub.add_parser("note"); s.add_argument("run")
    s.add_argument("--verdict", choices=VERDICTS)
    s.add_argument("--cause", choices=CAUSES)
    s.add_argument("--gap", choices=GAPS)
    s.add_argument("--gap-detail", help="契约具体缺在哪（自由文本，配合 --gap 的分类）")
    s.add_argument("--hand-fixed", action="store_true")
    s.add_argument("--level", choices=LEVELS)
    s.add_argument("--task"); s.add_argument("--comment")
    for k in ("accepted", "rejected", "missed"):
        s.add_argument(f"--{k}", type=nonnegative_int)
    s.set_defaults(fn=cmd_note, note_parser=s)
    s = sub.add_parser("stats"); s.add_argument("--since", default=DEFAULT_SINCE)
    s.add_argument("--by-model", action="store_true"); s.add_argument("--by-lead", action="store_true")
    s.set_defaults(fn=cmd_stats)
    s = sub.add_parser("efficiency"); s.add_argument("--since", default=DEFAULT_SINCE); s.set_defaults(fn=cmd_efficiency)
    s = sub.add_parser("list"); s.add_argument("--last", type=int, default=50); s.set_defaults(fn=cmd_list)
    s = sub.add_parser("scored"); s.add_argument("run"); s.add_argument("--strict", action="store_true"); s.set_defaults(fn=cmd_scored)
    s = sub.add_parser("note-cmd"); s.add_argument("run"); s.set_defaults(fn=cmd_note_cmd)
    a = p.parse_args()
    os.umask(0o077)
    a.fn(a)


if __name__ == "__main__":
    main()
