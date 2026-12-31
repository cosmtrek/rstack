#!/usr/bin/env python3
"""委托台账（运行状态，不进仓库）：$RSTACK_HOME/state/delegate/records.jsonl（RSTACK_HOME 默认 ~/.rstack）

  ledger.py auto <run目录>      # dispatch.sh 结束时自动调用：按 meta 追加一行客观字段（含 lead_cli / lead_model）
  ledger.py note <run目录> --verdict pass|partial|fail|stop [--cause brief|env|capability|right_stop]
                 [--gap scope|undecided|fact|external|conflict --gap-detail "具体缺在哪"] [--hand-fixed] [--level 低|中|高] --task "一句话任务" --comment "一句话评价"
                 # 干净的首次侦察 / 施工轮初评 pass 时，可省略 --task 和 --comment。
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
import contextlib
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from types import SimpleNamespace

DEFAULT_SINCE = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()

RSTACK_HOME = os.path.expanduser(os.environ.get("RSTACK_HOME") or "~/.rstack")
STATE = os.path.join(RSTACK_HOME, "state", "delegate")
LEDGER = os.path.join(STATE, "records.jsonl")
RUNS = os.path.join(STATE, "runs")
# 审查（施工后审 diff）和评审（施工前评方案）都只记采纳 / 驳回 / 漏报，不计入施工任务。
REVIEW_STAGES = ("审查", "评审")
RUN_TS = re.compile(r"^(\d{8}-\d{6})-")
DISPATCH_HEAD = ("# 方案评审任务 ", "# 审查任务 ", "# 任务 ", "# 续派（任务 ")
STARTUP_ERROR = re.compile(r"failed to (?:create session|initialize thread)|already has an active writer|"
                           r"Not a directory \(os error 20\)|failed to launch", re.I)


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


def group_task_rounds(records):
    """Group tasks by stage bucket and order each group's rounds by start time."""
    tasks = {}
    for r in records:
        if r.get("stage") not in REVIEW_STAGES:
            tasks.setdefault(task_bucket(r), []).append(r)
    for rows in tasks.values():
        rows.sort(key=rec_ts)
    return tasks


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


def can_concisely_pass(r, rows):
    if (r.get("stage") not in ("侦察", "施工") or r.get("exit") != 0
            or r.get("warn") or r.get("resume_of") or r.get("verdict")):
        return False
    rounds = group_task_rounds(rows)[task_bucket(r)]
    return next((row for row in rounds if not startup_without_artifact(row)), None) is r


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
            concise = (a.verdict == "pass" and not a.hand_fixed
                       and a.cause is None and a.gap is None and a.gap_detail is None
                       and can_concisely_pass(r, recs))
            fields = ("verdict",) if concise else ("verdict", "task", "comment")
            required = [f"--{k}" for k in fields if getattr(a, k) is None]
            if required:
                a.note_parser.error("the following arguments are required: " + ", ".join(required))
            if a.verdict != "pass" and not a.cause and r.get("stage") not in REVIEW_STAGES:
                raise SystemExit(f"verdict={a.verdict} 时要填 --cause。" + NOTE_HINT)
            if a.cause in ("brief", "right_stop") and not a.gap:
                raise SystemExit(f"cause={a.cause} 时要填 --gap。" + NOTE_HINT)
            r.update(verdict=a.verdict, cause=a.cause, gap=a.gap, gap_detail=a.gap_detail or None,
                     hand_fixed=a.hand_fixed, level=a.level,
                     task=r.get("label") if a.task is None else a.task, comment=a.comment)
            for k in ("accepted", "rejected", "missed"):
                if getattr(a, k) is not None:
                    r[k] = getattr(a, k)
            save(recs)
            return
    raise SystemExit(f"台账里没有 run={name}（dispatch 未自动记录？）")


def note_template(run, stage, *, concise=False):
    """填好 run 路径的 note 命令模板，尖括号处由 Lead 替换。"""
    head = f'{shlex.quote(os.path.realpath(__file__))} note {shlex.quote(run)}'
    if concise:
        return head + " --verdict pass"
    if stage in REVIEW_STAGES:
        return (head + " --verdict <pass|partial|fail> --accepted <N> --rejected <N> [--missed <N>] [--level <低|中|高>]"
                ' --task "…" --comment "…"')
    return (head + " --verdict <pass|partial|fail|stop> [--cause <" + "|".join(CAUSES) + ">]"
            " [--gap <" + "|".join(GAPS) + '> --gap-detail "…"] [--hand-fixed] [--level <低|中|高>]'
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
    name = os.path.basename(a.run.rstrip("/"))
    rows = load()
    r = next((r for r in reversed(rows) if r.get("run") == name), None)
    print(note_template(a.run, (r or {}).get("stage"), concise=r is not None and can_concisely_pass(r, rows)))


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


def _analytics():
    scripts = str(Path(__file__).resolve().parent)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import analytics
    return analytics


def _offline_source():
    # Importlib callers may execute this file without registering it in sys.modules.
    module = sys.modules.get(__name__)
    return module if module is not None and vars(module) is globals() else SimpleNamespace(**globals())


def cmd_stats(a):
    return _analytics().cmd_stats(a, source=_offline_source())


def cmd_efficiency(a):
    return _analytics().cmd_efficiency(a, source=_offline_source())


def retro_report(since_ts, until_ts, agy_extra=None, *, retro_cuts=None):
    return _analytics().retro_report(since_ts, until_ts, agy_extra, retro_cuts, source=_offline_source())


def run_events(run, *, record=None):
    return _analytics().run_events(run, record=record, source=_offline_source())


def main_session_tokens(since, until=None, agy_extra=None, retro_cuts=None):
    return _analytics().main_session_tokens(since, until, agy_extra, retro_cuts, source=_offline_source())


def delegated_ids():
    return _analytics().delegated_ids(source=_offline_source())


def command_env_error(item):
    return _analytics().command_env_error(item)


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
    s.add_argument("--level", choices=LEVELS, default=None)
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
