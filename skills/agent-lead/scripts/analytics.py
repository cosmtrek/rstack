"""Read-only reporting and dispatch replay for the agent-lead ledger."""

import argparse
import collections
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import shlex
import sys

import ledger

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from lib.rstack_shared import paths, sessions, tool_classify  # noqa: E402

NON_LEAD_USER = ("<bot_context", "[T3 Code: the agent in T3 thread ", "You are T3Bot,")
# 仅匹配诊断行的错误正文。源码、文档、测试夹具及成功命令的原始输出不作错误证据。
ENV_DIAGNOSTIC = re.compile(
    r"^\s*(?:(?:[\w./+-]+(?::\d+){0,2}|(?:Permission|Connection|Timeout|OS)Error|cause):\s+"
    r"|\[[\w-]+\]\s+(?:\[(?:ERROR|WARN)\]|连接失败)\s+)"
    r".*?(\bread-only file system\b|\boperation not permitted\b|\bpermission denied\b|"
    r"\bno local token\b|\bnot writable\b|\bsandbox (?:denied|blocked)\b|\bEACCES\b|"
    r"\bconnection refused\b|\b(?:request|connection|handshake operation) timed out\b|"
    r"\b(?:401 Unauthorized|403 Forbidden)\b)", re.I)
ENV_MESSAGE = re.compile(r"Request timed out|Connection refused|no local token|401 Unauthorized|403 Forbidden", re.I)

FOLLOW = 20
HEAVY_READS = 60
SKIP_USER = ("<", "[Request", "Base directory for this skill", "This session is being continued",
             "Delegated task", "# AGENTS.md", "# 方案评审任务", "# 审查任务", "# 任务 ", "Context handoff", "[Historical")


def _json_lines(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        for line_no, line in enumerate(f):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                yield line_no, d


def _ledger_records(source, until_ts=float("inf"), *, exclude_smoke=True):
    """Return the reporting population before the exclusive end of the window."""
    return [r for r in source.load() if r.get("run")
            and (not exclude_smoke or not (r.get("label") or "").startswith("smoke"))
            and ledger.rec_ts(r) < until_ts]


def delegated_ids(*, source=ledger):
    found = {host: set() for host in ("claude", "codex", "agy")}
    for host, sid in sessions.delegated_ids([source.RUNS]):
        found[host].add(sid)
    return found


def configured_agy_brains(extra=None):
    dirs = list(extra or ())
    for name, env_key in (("agent-lead.json", "AGENT_LEAD_CONFIG"), ("agent-retro.json", "AGENT_RETRO_CONFIG")):
        path = Path(os.environ.get(env_key) or paths.config_dir() / name).expanduser()
        dirs.extend(sessions.agy_config_dirs(paths.load_json_config(path)) or ())
    return dirs


def _window_end(path, since_ts, until_ts, cuts):
    cut = min(until_ts, cuts.get(os.fspath(path), float("inf")))
    if cut <= since_ts:
        return None
    try:
        return cut if os.path.getmtime(path) >= since_ts else None
    except OSError:
        return None


def _claude_files(since_ts, until_ts, cuts, delegated):
    for path in sessions.discover_claude():
        cut = _window_end(path, since_ts, until_ts, cuts)
        if cut is not None and path.stem not in delegated:
            yield path, cut


def _codex_files(since_ts, until_ts, cuts, delegated):
    for path, _ in sessions.discover_codex():
        cut = _window_end(path, since_ts, until_ts, cuts)
        if cut is None:
            continue
        meta = sessions.codex_session_meta(path)
        if not ((meta.get("ids") or set()) & delegated or meta.get("id") in delegated
                or meta.get("is_subagent") or meta.get("is_bot") or sessions.is_bot_cwd(meta.get("cwd"))):
            yield path, cut


def _agy_files(since_ts, until_ts, cuts, delegated, extra):
    for brain in sessions.agy_brain_dirs(configured_agy_brains(extra)):
        summaries = sessions.agy_summaries(brain)
        for cid, path in sessions.agy_conversations(brain):
            cut = _window_end(path, since_ts, until_ts, cuts)
            if cut is None or cid in delegated:
                continue
            summary = summaries.get(cid)
            if summary and ((summary.depth is not None and summary.depth > 0)
                            or any(sessions.is_bot_cwd(w) for w in summary.workspaces)):
                continue
            yield cid, path, cut


def _agy_is_non_lead(text):
    return text.startswith(NON_LEAD_USER) or (text.startswith(ledger.DISPATCH_HEAD) and "派发时的工作区快照" in text[:600])


def cmd_stats(a, *, source=ledger):
    # 先按任务聚合全部记录，再按任务首轮时间过滤：否则跨天任务只剩后几轮，会被误算成一次通过。
    since_ts = ledger.parse_since_ts(a.since)
    recs = _ledger_records(source, exclude_smoke=False)
    by_run = {r["run"]: r for r in recs}
    tasks = {t: rs for t, rs in ledger.group_task_rounds(recs).items() if ledger.rec_ts(rs[0]) >= since_ts}
    reviews = [r for r in recs if r.get("stage") in ledger.REVIEW_STAGES and ledger.rec_ts(r) >= since_ts]
    reviewed = {ledger.task_of(r) for r in reviews if r.get("stage") == "审查" and not source.startup_without_artifact(r)}

    def group(tid, rs):
        # 侦察续派成施工的任务算施工。
        stage = "施工" if any(r.get("stage") == "施工" for r in rs) else rs[0].get("stage") or "?"
        g = f"{rs[0].get('origin') or '?'} · {stage}"
        if tid in reviewed and stage != "评估":
            g += " · 审查过"
        if getattr(a, "by_lead", False):
            g += f" · Lead={ledger.lead_of(rs)}"
        if a.by_model:
            g += f" · {ledger.model_of(rs)}"
        return g

    rows = collections.defaultdict(collections.Counter)
    causes = collections.defaultdict(collections.Counter)
    lead_rows = collections.defaultdict(collections.Counter)
    lead_causes = collections.defaultdict(collections.Counter)
    gaps = collections.Counter()
    unscored = []
    for (tid, _), rs in tasks.items():
        last = source.latest_review_round(rs)
        if not last.get("verdict"):
            if not ledger.covered_nested_run(last, by_run):
                unscored.append(tid)
            continue
        g = group(tid, rs)
        lg = ledger.lead_of(rs)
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
            if not ledger.covered_nested_run(r, by_run):
                unscored.append(r["run"])
            continue
        rk = (r["stage"], ledger.model_of([r]) + (f" · Lead={ledger.lead_of([r])}" if getattr(a, "by_lead", False) else ""))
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


def run_events(run, *, record=None, source=ledger):
    """读一次派发的事件（codex 的 jsonl、agy 的 json 或 claude 的 json）：token 用量、命令数、失败命令、环境类失败样例。"""
    out = {"in": 0, "cached": 0, "out": 0, "cmds": 0, "fail": 0, "env": 0, "env_samples": []}
    run_dir = os.path.join(source.RUNS, run)
    try:
        meta = ledger.read_meta(run_dir)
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


def _changed_areas(run, *, source=ledger):
    def read(name):
        try:
            with open(os.path.join(source.RUNS, run, name), encoding="utf-8", errors="replace") as f:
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


def parallelism_report(window_runs, *, source=ledger):
    records = sorted(
        (r for r in window_runs if r.get("run")
         and not (r.get("label") or "").startswith("smoke")
         and isinstance(r.get("secs"), (int, float)) and not isinstance(r["secs"], bool)
         and 0 < r["secs"] and math.isfinite(r["secs"])),
        key=ledger.rec_ts,
    )
    stages = ("侦察", "施工")
    by_stage = collections.defaultdict(list, {stage: [] for stage in stages})
    by_lead = collections.defaultdict(lambda: {stage: [] for stage in stages})
    serial_groups = collections.defaultdict(list)
    intervals = []
    for i, r in enumerate(records):
        start = ledger.rec_ts(r)
        item = (start, start + r["secs"], i)
        intervals.append(item)
        stage = r.get("stage")
        if stage:
            by_stage[stage].append(item)
        if stage in stages:
            by_lead[ledger.lead_label(r)][stage].append(item)
        if r.get("req"):
            serial_groups[("req", r["req"])].append(item)
        workdir = r.get("workdir")
        if not workdir:
            try:
                workdir = ledger.read_meta(os.path.join(source.RUNS, r["run"])).get("workdir")
            except OSError:
                pass
        if workdir:
            day = dt.datetime.fromtimestamp(start).date()
            serial_groups[("workdir", day, os.path.normpath(workdir))].append(item)

    pairs = {}
    for (match, *_), group in serial_groups.items():
        for (_, end, i), (start, _, j) in zip(group, group[1:]):
            first, second = records[i], records[j]
            gap = start - end
            if (first.get("stage") == second.get("stage") == "施工" and 0 <= gap <= 600
                    and not second.get("resume_of") and ledger.task_of(first) != ledger.task_of(second)):
                first_req, second_req = first.get("req") or None, second.get("req") or None
                sample = dict(req=first_req if first_req == second_req else None,
                              first_req=first_req, second_req=second_req, match=match, lead=ledger.lead_of([first, second]),
                              first_run=first["run"], second_run=second["run"],
                              first_secs=first["secs"], second_secs=second["secs"], gap_secs=gap)
                if match == "req" or (i, j) not in pairs:
                    pairs[i, j] = sample

    def solo(stage, minimum):
        overlapped = _overlapped(by_stage[stage], 0)
        for _, _, i in sorted(by_stage[stage], key=lambda item: -records[item[2]]["secs"]):
            r = records[i]
            if i not in overlapped and r["secs"] >= minimum:
                yield r, dict(run=r["run"], task=ledger.task_of(r), lead=ledger.lead_label(r), secs=r["secs"])

    long_recon = [dict(sample, label=r.get("label"), verdict=r.get("verdict"))
                  for r, sample in solo("侦察", 300)][:8]
    wide_exec = []
    for r, sample in solo("施工", 600):
        areas = _changed_areas(r["run"], source=source)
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


def cmd_efficiency(a, *, source=ledger):
    since_ts = ledger.parse_since_ts(a.since)
    recs = [r for r in _ledger_records(source) if ledger.rec_ts(r) >= since_ts]
    rows = collections.defaultdict(collections.Counter)
    slow = []
    disp = collections.Counter()
    for r in recs:
        ev = source.run_events(r["run"], record=r)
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
    m = source.main_session_tokens(since_ts)
    tot_in = m["in"] + disp["in"]
    if tot_in:
        hosts = "、".join(f"{h} {c.get('sessions', 0)} 会话/{c.get('in', 0) / 1e6:.1f}M" for h, c in m["by_host"].items())
        print(f"- token：主会话（共 {m['sessions']} 个会话：{hosts or '无'}）输入 {m['in'] / 1e6:.1f}M（缓存 {m['cached'] / 1e6:.1f}M）输出 {m['out'] / 1e6:.2f}M；"
              f"派发（codex / agy / claude）输入 {disp['in'] / 1e6:.1f}M（缓存 {disp['cached'] / 1e6:.1f}M）输出 {disp['out'] / 1e6:.2f}M；"
              f"派发占总输入 {disp['in'] / tot_in:.0%}")
    else:
        print("- token：无数据")
    print("  注：各模型单价不同，比例只看工作量分布；主会话已排除子代理与 dispatch.sh 派出的无头会话。")
    parallelism = parallelism_report(recs, source=source)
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


def retro_report(since_ts, until_ts, agy_extra=None, retro_cuts=None, *, source=ledger):
    """供 agent-retro/scripts/scan.py 调用：汇总 [since_ts, until_ts) 内的委派效果、按 Lead 模型对比与执行效率。

    任务按首轮落在本期归入本期，只看期末之前的轮次：下期的返工不回写本期，同一窗口重算结果不变。
    往期首派、本期又有轮次的任务单列为 reopened，否则跨期返工哪一期都不计，一次通过率会偏高。
    """
    recs = _ledger_records(source, until_ts)
    by_run = {r["run"]: r for r in recs}
    tasks_all = ledger.group_task_rounds(recs)
    window_runs = [r for r in recs if since_ts <= ledger.rec_ts(r)]
    reviews = [r for r in window_runs if r.get("stage") in ledger.REVIEW_STAGES]
    tasks = {t: rs for t, rs in tasks_all.items() if since_ts <= ledger.rec_ts(rs[0])}
    reopened = {t: rs for t, rs in tasks_all.items()
                if ledger.rec_ts(rs[0]) < since_ts and any(since_ts <= ledger.rec_ts(r) for r in rs)}
    reviewed = {ledger.task_of(r) for r in recs if r.get("stage") == "审查" and not source.startup_without_artifact(r)}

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
        last = source.latest_review_round(rs)
        if not last.get("verdict"):
            if not ledger.covered_nested_run(last, by_run):
                unscored.append(tid)
            continue
        all_scored.append((rs, last))
        st = "施工" if any(r.get("stage") == "施工" for r in rs) else (rs[0].get("stage") or "?")
        if tid in reviewed and st == "施工":
            st += "·审查过"
        by_stage_items[st].append((rs, last))
        by_lead_items[ledger.lead_of(rs)].append((rs, last))
        for r in rs:
            if r.get("gap"):
                gaps[r["gap"]] += 1

    reopened_items = []
    reopened_causes = collections.Counter()
    reopened_gaps = collections.Counter()
    for (tid, _), rs in reopened.items():
        cur = [r for r in rs if since_ts <= ledger.rec_ts(r)]
        effective = source.latest_review_round(rs)
        if not effective.get("verdict") and not ledger.covered_nested_run(effective, by_run):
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
                   for r in rs if since_ts <= ledger.rec_ts(r) and r.get("gap_detail")]

    rev_buckets = collections.defaultdict(list)
    for r in reviews:
        if not r.get("verdict"):
            if not ledger.covered_nested_run(r, by_run):
                unscored.append(r["run"])
            continue
        rev_buckets[f"{r['stage']}·{ledger.model_of([r])}"].append(r)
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
        ev = source.run_events(r["run"], record=r)
        if not ev:
            continue
        st = r.get("stage") or "?"
        c = eff_stage[st]
        c["runs"] += 1; c["secs"] += r.get("secs", 0); c["cmds"] += ev["cmds"]
        c["fail"] += ev["fail"]; c["env"] += ev["env"]
        for tk in ("in", "cached", "out"):
            disp_tok[tk] += ev[tk]
        slow.append({
            "run": r["run"], "stage": st, "lead": ledger.lead_label(r), "model": r.get("model") or "?",
            "secs": r.get("secs", 0), "cmds": ev["cmds"], "fail": ev["fail"],
            "env": ev["env"], "cause": r.get("cause"), "env_samples": ev["env_samples"],
        })
    slow.sort(key=lambda x: -x["secs"])
    main_tok = source.main_session_tokens(since_ts, until_ts, agy_extra=agy_extra, retro_cuts=retro_cuts)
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
            "parallelism": parallelism_report(window_runs, source=source),
            "tokens": {
                "main_sessions": main_tok["sessions"],
                "main_in": main_tok["in"], "main_cached": main_tok["cached"], "main_out": main_tok["out"],
                "main_by_host": main_tok["by_host"],
                "dispatch_in": disp_tok["in"], "dispatch_cached": disp_tok["cached"], "dispatch_out": disp_tok["out"],
                "dispatch_input_share": round(disp_tok["in"] / tot_in, 3) if tot_in else None,
            },
        },
    }


def main_session_tokens(since, until=None, agy_extra=None, retro_cuts=None, *, source=ledger):
    """三家宿主（Claude Code / Codex / agy）主会话的 token 用量，排除子代理与 dispatch.sh 派发会话。"""
    since_ts = since if isinstance(since, (int, float)) else ledger.parse_since_ts(since)
    until_ts = float("inf") if until is None else (until if isinstance(until, (int, float)) else ledger.parse_since_ts(until))
    delegated = delegated_ids(source=source)
    cuts = retro_cuts or {}
    by_host = {h: collections.Counter() for h in ("claude", "codex", "agy")}
    by_model = collections.defaultdict(collections.Counter)

    for p, cut in _claude_files(since_ts, until_ts, cuts, delegated["claude"]):
        seen = set()
        skip_file = False
        for _, o in _json_lines(p):
            if sessions.is_bot_cwd(o.get("cwd")):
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
            if sessions.claude_is_non_interactive(o) or o.get("type") != "assistant":
                continue
            x = sessions.parse_iso_ts(o.get("timestamp"))
            if x is None or not (since_ts <= x < cut):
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

    for p, cut in _codex_files(since_ts, until_ts, cuts, delegated["codex"]):
        counted = False
        skip_file = False
        cur_model = "codex"
        seen_totals = set()
        for _, o in _json_lines(p):
            pl = o.get("payload") or {}
            if o.get("type") == "session_meta":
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
                x = sessions.parse_iso_ts(o.get("timestamp"))
                info = pl.get("info") if isinstance(pl.get("info"), dict) else {}
                tot = info.get("total_token_usage") if isinstance(info.get("total_token_usage"), dict) else {}
                last = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else {}
                sig = (tot.get("input_tokens"), tot.get("output_tokens"))
                if sig != (None, None):
                    if sig in seen_totals:
                        continue
                    seen_totals.add(sig)
                if x is None or not (since_ts <= x < cut) or not last:
                    continue
                tin = last.get("input_tokens", 0)
                tcached = last.get("cached_input_tokens", 0)
                tout = last.get("output_tokens", 0)
                by_host["codex"]["in"] += tin; by_host["codex"]["cached"] += tcached; by_host["codex"]["out"] += tout
                by_model[cur_model]["in"] += tin; by_model[cur_model]["cached"] += tcached; by_model[cur_model]["out"] += tout
                counted = True
        if counted and not skip_file:
            by_host["codex"]["sessions"] += 1

    for _, p, cut in _agy_files(since_ts, until_ts, cuts, delegated["agy"], agy_extra):
        counted = False
        skip_file = False
        seen_steps = set()
        for _, o in _json_lines(p):
            if o.get("type") == "USER_INPUT" and o.get("source") == "USER_EXPLICIT" and not counted:
                ut = sessions.agy_user_text(o.get("content"))
                if _agy_is_non_lead(ut):
                    skip_file = True
                    break
            if o.get("type") != "PLANNER_RESPONSE":
                continue
            step = o.get("step_index")
            if step is not None:
                if step in seen_steps:
                    continue
                seen_steps.add(step)
            x = sessions.parse_iso_ts(o.get("created_at"))
            if x is None or not (since_ts <= x < cut):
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


def load_records(until_ts=float("inf")):
    """Index dispatch labels against the same chronological task rounds used by reports."""
    tasks = ledger.group_task_rounds(_ledger_records(ledger, until_ts))
    idx, bytask = [], {}
    for (tid, evaluation), rounds in tasks.items():
        if evaluation:
            continue
        bytask[tid] = rounds
        for row in rounds:
            match = re.search(r"(\d{8}-\d{6})-\w+?-(.+)$", os.path.basename(row["run"].rstrip("/")))
            if match:
                label = re.sub(r"-r\d+$", "", match[2])
                idx.append((dt.datetime.fromtimestamp(ledger.rec_ts(row)), label, row, tid))
    idx.sort(key=lambda row: row[0])
    return idx, bytask


def outcome(idx, bytask, label, when, until_ts=float("inf")):
    match = next((tid for t, name, row, tid in idx
                  if name == label and abs((t - when).total_seconds()) < 900 and ledger.rec_ts(row) < until_ts), None)
    if match is None:
        return None
    rounds = sorted((row for row in bytask[match] if ledger.rec_ts(row) < until_ts), key=ledger.rec_ts)
    if not rounds:
        return None
    last = ledger.latest_review_round(rounds)
    if not last.get("verdict"):
        return None
    return dict(tid=match, date=rounds[0].get("date"), rounds=len(rounds),
                onepass=len(rounds) == 1 and last["verdict"] == "pass" and not last.get("hand_fixed"),
                final=last["verdict"] == "pass", hand=any(row.get("hand_fixed") for row in rounds),
                cause=[row["cause"] for row in rounds if row.get("cause")], lead=ledger.lead_of(rounds))


def iter_main_sessions(since_ts, until_ts, agy_extra=None, retro_cuts=None, *, with_turn_ids=False):
    """产出三端主会话；事件默认是 (时间戳, 工具名, 参数)，可附加批次标识和当前模型。"""
    delegated = delegated_ids()
    cuts = retro_cuts or {}

    def event(ts, name, inp, turn, model):
        return (ts, name, inp, turn, model) if with_turn_ids else (ts, name, inp)

    for p, cut in _claude_files(since_ts, until_ts, cuts, delegated["claude"]):
        src = "cl:" + p.name[:8]
        ev, model, first_user, skip = [], "claude", "", False
        for line_no, d in _json_lines(p):
            if d.get("forkedFrom"):
                continue
            if d.get("type") == "user" and d.get("entrypoint") == "sdk-cli":
                skip = True
                break
            if sessions.is_bot_cwd(d.get("cwd")):
                skip = True
                break
            if sessions.claude_is_non_interactive(d):
                continue
            msg = d.get("message") or {}
            c = msg.get("content")
            if d.get("type") == "user" and not ev and not d.get("isMeta"):
                ut0 = c if isinstance(c, str) else " ".join(b.get("text", "") for b in (c or []) if isinstance(b, dict) and b.get("type") == "text")
                if ut0.lstrip().startswith(NON_LEAD_USER):
                    skip = True
                    break
            x = sessions.parse_iso_ts(d.get("timestamp"))
            if x is not None and x < cut and d.get("type") == "assistant" and msg.get("model"):
                model = msg["model"]
            if x is None or not (since_ts <= x < cut):
                continue
            if d.get("type") == "user" and not first_user and not d.get("isMeta"):
                ut = c if isinstance(c, str) else " ".join(b.get("text", "") for b in (c or []) if isinstance(b, dict))
                ut = ut.strip()
                if ut and not ut.startswith(SKIP_USER):
                    first_user = ut[:80].replace("\n", " ")
            if d.get("type") != "assistant":
                continue
            if not isinstance(c, list):
                continue
            for b in c:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    ev.append(event(x, b.get("name") or "?", b.get("input") or {}, msg.get("id") or line_no, model))
        if ev and not skip:
            yield src, "claude", model, first_user, ev

    for p, cut in _codex_files(since_ts, until_ts, cuts, delegated["codex"]):
        src = "cx:" + p.name[-18:-6]
        ev, model, first_user, skip = [], "codex", "", False
        batch, previous_call, batch_ts = None, False, None
        for line_no, d in _json_lines(p):
            pl = d.get("payload") or {}
            x = sessions.parse_iso_ts(d.get("timestamp"))
            if d.get("type") == "session_meta":
                if pl.get("model") and (x is None or x < cut):
                    model = pl["model"]
            elif d.get("type") == "response_item" and pl.get("type") == "message" and pl.get("role") == "user" and not ev:
                cnt0 = pl.get("content")
                ut0 = cnt0 if isinstance(cnt0, str) else " ".join(b.get("text", "") for b in (cnt0 or []) if isinstance(b, dict))
                if ut0.lstrip().startswith(NON_LEAD_USER):
                    skip = True
                    break
            elif d.get("type") == "turn_context" and pl.get("model") and (x is None or x < cut):
                model = pl["model"]
            pt = pl.get("type")
            is_call = pt in ("function_call", "custom_tool_call", "local_shell_call")
            if d.get("type") == "response_item" and is_call:
                if batch is None or not (previous_call or (x is not None and x == batch_ts)):
                    batch = line_no
                batch_ts, previous_call = x, True
            elif d.get("type") in ("response_item", "turn_context"):
                previous_call = False
                if d.get("type") == "turn_context" or pt in ("message", "reasoning"):
                    batch = None
            elif d.get("type") == "event_msg" and pt in ("task_started", "task_complete", "turn_aborted"):
                batch, previous_call = None, False
            if x is None or not (since_ts <= x < cut) or d.get("type") != "response_item":
                continue
            if pt == "message" and pl.get("role") == "user" and not first_user:
                cnt = pl.get("content")
                ut = cnt if isinstance(cnt, str) else " ".join(b.get("text", "") for b in (cnt or []) if isinstance(b, dict))
                ut = ut.strip()
                if ut and not ut.startswith(SKIP_USER):
                    first_user = ut[:80].replace("\n", " ")
            elif is_call:
                ev.append(event(x, pl.get("name") or pt, pl, batch, model))
        if ev and not skip:
            yield src, "codex", model, first_user, ev

    for cid, p, cut in _agy_files(since_ts, until_ts, cuts, delegated["agy"], agy_extra):
        src = "ag:" + cid[:8]
        ev, model, first_user, skip = [], "agy", "", False
        seen_steps = set()
        for line_no, d in _json_lines(p):
            t = d.get("type")
            x = sessions.parse_iso_ts(d.get("created_at"))
            if t == "USER_INPUT" and d.get("source") == "USER_EXPLICIT":
                ut = sessions.agy_user_text(d.get("content"))
                if not ev and _agy_is_non_lead(ut):
                    skip = True
                    break
                if not first_user and x is not None and since_ts <= x < cut and ut and not ut.startswith(SKIP_USER):
                    first_user = ut[:80].replace("\n", " ")
            elif t == "PLANNER_RESPONSE":
                step = d.get("step_index")
                if step is not None:
                    if step in seen_steps:
                        continue
                    seen_steps.add(step)
                if d.get("model") and x is not None and x < cut:
                    model = d["model"]
                if x is None or not (since_ts <= x < cut):
                    continue
                turn = ("step", step) if step is not None else ("line", line_no)
                for c in d.get("tool_calls") or []:
                    if isinstance(c, dict):
                        ev.append(event(x, c.get("name") or "?",
                                        c.get("args") if isinstance(c.get("args"), dict) else {}, turn, model))
        if ev and not skip:
            yield src, "agy", model, first_user, ev


DISPATCH_DELIVER = {"侦察": "结论", "施工": "代码"}
FANOUT_STAGE = {"结论": "recon", "代码": "exec"}


def _dispatch_invocations(cmd):
    """Parse dispatches recognized by the hook, without evaluating shell expansions."""
    for cmd, match in tool_classify.dispatch_sites(cmd):
        env, args = {}, []
        try:
            prefix = shlex.split(match.group().lstrip(";&|("))[:-1]
            if prefix[:1] == ["env"]:
                prefix = prefix[1:]
            for word in prefix:
                if not re.match(r"^[A-Za-z_]\w*=", word):
                    break
                key, value = word.split("=", 1)
                env[key] = value

            tail = cmd[match.end():].partition("\n")[0]
            lexer = shlex.shlex(tail, posix=True, punctuation_chars=True)
            lexer.whitespace_split = True
            for word in lexer:
                if word and all(c in ";&|()<>" for c in word):
                    break
                args.append(word)
                if len(args) == 4:
                    break
        except ValueError:
            args = []

        stage = env.get("STAGE")
        deliver = args[2] if len(args) >= 3 else None
        if "REVIEW_BASE" in env or "REVIEW" in env:
            kind = None
        elif stage:
            kind = DISPATCH_DELIVER.get(stage)
            if not env.get("RESUME") and kind != deliver:
                kind = None
        else:
            kind = deliver if deliver in FANOUT_STAGE else None
        yield kind, env, args


def _fanout_summary(counts):
    turns = len(counts)
    parallel = sum(n >= 2 for n in counts)
    return dict(turns=turns, parallel_turns=parallel, fanout_rate=parallel / turns if turns else None,
                max_fanout=max(counts, default=0))


def analyze(since_ts, until_ts=float("inf"), agy_extra=None, retro_cuts=None):
    idx, bytask = load_records(until_ts)
    threshold = tool_classify.get_threshold()
    dispatches, nudges, seen = [], [], set()
    dispatched_sessions = 0
    missed_heavy = []
    sessions_by_host = collections.Counter()
    categories = ("recon", "exec", "all")
    fanout_counts = {k: [] for k in categories}
    lead_counts = collections.defaultdict(lambda: {k: [] for k in ("recon", "exec")})

    for src, host, model, first_user, ev in iter_main_sessions(
            since_ts, until_ts, agy_extra=agy_extra, retro_cuts=retro_cuts, with_turn_ids=True):
        sessions_by_host[host] += 1
        n = sess = max_streak = disp_cnt = 0
        pend = []
        batches = collections.defaultdict(collections.Counter)
        lead_batches = collections.defaultdict(collections.Counter)
        for i, (x, name, inp, turn, step_model) in enumerate(ev):
            k = tool_classify.kind(name, inp)
            cmds = tool_classify.extract_commands(name, inp)
            invocations = [call for cmd in cmds for call in _dispatch_invocations(cmd)]
            if name in tool_classify.DELEGATE_TOOLS or invocations:
                stages = {FANOUT_STAGE[kind] for kind, _, _ in invocations if kind}
                batches[turn].update(stages)
                batches[turn]["all"] += 1
                lead_batches[step_model, turn].update(stages)
                disp_cnt += 1
                o = None
                for kind, env, args in invocations:
                    if not kind or len(args) != 4 or any(env.get(k) for k in ("RESUME", "TASK")):
                        continue
                    result = outcome(idx, bytask, args[3], dt.datetime.fromtimestamp(x), until_ts)
                    if result is None:
                        continue
                    if o is None:
                        o = result
                    if result["tid"] not in seen:
                        seen.add(result["tid"])
                        dispatches.append(dict(result, kind=kind, since=n, sess=sess, host=host, src=src))
                for p in pend:
                    if i - p["at"] <= FOLLOW and p["result"] is None:
                        p["result"] = "dispatch"; p["o"] = o
            if k == "skip":
                continue
            if k == "reset":
                for p in pend:
                    if p["result"] is None:
                        p["result"] = "write"; p["after"] = i - p["at"]
                n = 0
                pend = [p for p in pend if p["result"] is None]
                continue
            n += 1; sess += 1
            if n > max_streak:
                max_streak = n
            if n == threshold:
                p = dict(at=i, result=None, o=None, after=None, host=host, src=src)
                nudges.append(p); pend.append(p)
        for p in pend:
            if p["result"] is None:
                p["result"] = "end"; p["after"] = len(ev) - p["at"]
        if disp_cnt > 0:
            dispatched_sessions += 1
            for k in categories:
                fanout_counts[k].extend(batch[k] for batch in batches.values() if batch[k])
            for (step_model, _), batch in lead_batches.items():
                lead = lead_counts[f"{host}/{step_model}"]
                for stage, count in batch.items():
                    lead[stage].append(count)
        elif sess >= HEAVY_READS:
            missed_heavy.append({
                "src": src, "host": host, "lead_model": model,
                "reads": sess, "max_streak": max_streak, "user": first_user,
            })

    missed_heavy.sort(key=lambda r: (-r["reads"], -r["max_streak"]))
    nc = collections.Counter(p["result"] for p in nudges)
    after = sorted(p["after"] for p in nudges if p["after"] is not None)
    return {
        "sessions_by_host": dict(sessions_by_host),
        "dispatched_sessions": dispatched_sessions,
        "dispatches": dispatches,
        "nudges": {
            "threshold": threshold,
            "total": len(nudges),
            "dispatch": nc["dispatch"],
            "write": nc["write"],
            "end": nc["end"],
            "median_after_no_dispatch": after[len(after) // 2] if after else None,
            "over_30_after": sum(x > 30 for x in after),
            "dispatched_outcomes": [p["o"] for p in nudges if p["o"]],
        },
        "missed_heavy_count": len(missed_heavy),
        "missed_heavy": missed_heavy[:8],
        "fanout": {
            **{k: _fanout_summary(v) for k, v in fanout_counts.items()},
            "by_lead": {name: {k: _fanout_summary(v) for k, v in groups.items()}
                        for name, groups in sorted(lead_counts.items())},
        },
    }


def main():
    default_since = (dt.datetime.now().astimezone() - dt.timedelta(days=30)).isoformat(timespec="seconds")
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=default_since)
    ap.add_argument("--until")
    a = ap.parse_args()
    since_ts = sessions.parse_iso_ts(a.since)
    until_ts = sessions.parse_iso_ts(a.until) if a.until else float("inf")
    res = analyze(since_ts, until_ts)
    dispatches = res["dispatches"]
    ds = sorted(r["date"] for r in dispatches if r.get("date"))
    hosts = "、".join(f"{h} {n}" for h, n in sorted(res["sessions_by_host"].items()))
    print(f"since {a.since}（主会话：{hosts or '无'}；用过派发的会话 {res['dispatched_sessions']} 个）："
          f"关联到台账的新派任务 {len(dispatches)}，日期 {ds[0] if ds else '-'} ~ {ds[-1] if ds else '-'}（台账未记结论的不计）")
    b = lambda x: "0-14" if x < 15 else "15-29" if x < 30 else "30-59" if x < 60 else "60+"
    for kind, key, label in (("结论", "since", "派发前连续只读"), ("代码", "sess", "派发前本会话累计只读")):
        g = collections.defaultdict(list)
        for r in dispatches:
            if r["kind"] == kind:
                g[b(r[key])].append(r)
        print(f"== {kind} · 按{label}")
        for k in ("0-14", "15-29", "30-59", "60+"):
            L = g.get(k)
            if L:
                print(f"  {k:6} n={len(L):2} 一次通过 {sum(r['onepass'] for r in L)}/{len(L)} 最终通过 {sum(r['final'] for r in L)}/{len(L)} "
                      f"平均轮次 {sum(r['rounds'] for r in L)/len(L):.1f} 手修 {sum(r['hand'] for r in L)} "
                      f"原因 {dict(collections.Counter(c for r in L for c in r['cause']))}")
    nu = res["nudges"]
    print(f"== 提醒点复算（阈值 {nu['threshold']}）：共 {nu['total']} 次；{FOLLOW} 次调用内派发 {nu['dispatch']}，"
          f"转入写操作 {nu['write']}，会话结束 {nu['end']}")
    if nu["median_after_no_dispatch"] is not None:
        print(f"  没派的：提醒后到转入写操作或结束，中位 {nu['median_after_no_dispatch']} 次、超过 30 次的 {nu['over_30_after']} 个")
    od = nu["dispatched_outcomes"]
    if od:
        print(f"  提醒后派出去且有台账的 {len(od)} 个：一次通过 {sum(o['onepass'] for o in od)}，最终通过 {sum(o['final'] for o in od)}")
    print(f"== 疑似漏派主会话（累计只读 ≥{HEAVY_READS} 且 0 次派发）：共 {res['missed_heavy_count']} 个")
    for r in res["missed_heavy"]:
        print(f"  {r['src']} ({r['host']}/{r['lead_model']}) 累计只读 {r['reads']}、最长连读 {r['max_streak']}：{r['user']}")
    parts = []
    for key, label in (("recon", "侦察"), ("exec", "施工"), ("all", "全部")):
        d = res["fanout"][key]
        parts.append(f"{label} {d['parallel_turns']}/{d['turns']}，最大 {d['max_fanout']}")
    print("== 同回合扇出（并行回合 / 派发回合，最大扇出）：" + "；".join(parts))
