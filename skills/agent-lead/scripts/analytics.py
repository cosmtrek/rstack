"""Read-only outcome and efficiency reporting for the agent-lead ledger."""

import collections
import json
import os
import re

import ledger

# 仅匹配诊断行的错误正文。源码、文档、测试夹具及成功命令的原始输出不作错误证据。
ENV_DIAGNOSTIC = re.compile(
    r"^\s*(?:(?:[\w./+-]+(?::\d+){0,2}|(?:Permission|Connection|Timeout|OS)Error|cause):\s+"
    r"|\[[\w-]+\]\s+(?:\[(?:ERROR|WARN)\]|连接失败)\s+)"
    r".*?(\bread-only file system\b|\boperation not permitted\b|\bpermission denied\b|"
    r"\bno local token\b|\bnot writable\b|\bsandbox (?:denied|blocked)\b|\bEACCES\b|"
    r"\bconnection refused\b|\b(?:request|connection|handshake operation) timed out\b|"
    r"\b(?:401 Unauthorized|403 Forbidden)\b)", re.I)
ENV_MESSAGE = re.compile(r"Request timed out|Connection refused|no local token|401 Unauthorized|403 Forbidden", re.I)


def _ledger_records(source, until_ts=float("inf"), *, exclude_smoke=True):
    """Return the reporting population before the exclusive end of the window."""
    return [r for r in source.load() if r.get("run")
            and (not exclude_smoke or not (r.get("label") or "").startswith("smoke"))
            and ledger.rec_ts(r) < until_ts]


def cmd_stats(a, *, source=ledger):
    # 先按任务聚合全部记录，再按任务首轮时间过滤：否则跨天任务只剩后几轮，会被误算成一次通过。
    since_ts = ledger.parse_since_ts(a.since)
    recs = _ledger_records(source, exclude_smoke=False)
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
    """Count completed Codex commands and dispatch or command environment failures."""
    out = {"cmds": 0, "fail": 0, "env": 0, "env_samples": []}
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
            backend = (record or {}).get("cli") or meta.get("backend") or "codex"
            if backend == "codex":
                for line in f:
                    _count_command(line, out)
    except FileNotFoundError:
        return out if out["env"] else None
    return out


def _count_command(line, counts):
    try:
        event = json.loads(line)
    except ValueError:
        return
    if not isinstance(event, dict) or event.get("type") != "item.completed":
        return
    item = event.get("item")
    if not isinstance(item, dict) or item.get("type") != "command_execution":
        return
    counts["cmds"] += 1
    if item.get("exit_code") in (0, "0", None):
        return
    counts["fail"] += 1
    error = command_env_error(item)
    if error:
        counts["env"] += 1
        if len(counts["env_samples"]) < 2:
            counts["env_samples"].append(error)


def _efficiency(records, source):
    totals = collections.Counter()
    stages = collections.defaultdict(collections.Counter)
    slow = []
    for r in records:
        ev = source.run_events(r["run"], record=r)
        if ev is None:
            continue
        stage = r.get("stage") or "?"
        secs = r.get("secs", 0)
        counts = dict(runs=1, secs=secs, cmds=ev["cmds"], failed_cmds=ev["fail"], env_failures=ev["env"])
        stages[stage].update(counts)
        totals.update(counts)
        slow.append({
            "run": r["run"], "stage": stage, "lead": ledger.lead_label(r), "model": r.get("model") or "?",
            "secs": secs, "cmds": ev["cmds"], "fail": ev["fail"], "env": ev["env"],
            "cause": r.get("cause"), "env_samples": ev["env_samples"],
        })
    return {
        **{k: totals[k] for k in ("runs", "cmds", "failed_cmds", "env_failures")},
        "by_stage": {
            stage: dict(runs=c["runs"], mean_secs=round(c["secs"] / c["runs"]),
                        mean_cmds=round(c["cmds"] / c["runs"], 1),
                        failed_cmds=c["failed_cmds"], env_failures=c["env_failures"])
            for stage, c in sorted(stages.items())
        },
        "slowest": sorted(slow, key=lambda r: -r["secs"])[:5],
    }


def cmd_efficiency(a, *, source=ledger):
    since_ts = ledger.parse_since_ts(a.since)
    report = _efficiency((r for r in _ledger_records(source) if ledger.rec_ts(r) >= since_ts), source)
    print(f"口径：since={a.since}，按派发轮次（不含 smoke）；环境失败含派发超时和失败命令的环境诊断。")
    for stage, counts in report["by_stage"].items():
        print(f"- {stage}：{counts['runs']} 轮，平均 {counts['mean_secs']}s，平均命令 {counts['mean_cmds']:g}，"
              f"失败命令 {counts['failed_cmds']}，环境/超时 {counts['env_failures']}")
    print("- 最慢 5 轮（秒 / run / 命令 / 失败 / 环境类 / 复核原因 / 环境样例）：")
    for run in report["slowest"]:
        print(f"  {run['secs']}s {run['run']} 命令 {run['cmds']} 失败 {run['fail']} 环境 {run['env']} "
              f"{run['cause'] or '-'} {run['env_samples']}")


def retro_report(since_ts, until_ts, *, source=ledger):
    """供 agent-retro/scripts/scan.py 调用：汇总 [since_ts, until_ts) 内的委派效果、按 Lead 模型对比与执行效率。

    任务按首轮落在本期归入本期，只看期末之前的轮次：下期的返工不回写本期，同一窗口重算结果不变。
    往期首派、本期又有轮次的任务单列为 reopened，否则跨期返工哪一期都不计，一次通过率会偏高。
    """
    recs = _ledger_records(source, until_ts)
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
        if not effective.get("verdict"):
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
        "efficiency": _efficiency(window_runs, source),
    }
