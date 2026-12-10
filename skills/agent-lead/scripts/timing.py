#!/usr/bin/env python3
"""派发时机与漏派盘点（复盘用，只读）：把 Claude Code / Codex / Antigravity（agy）三端主会话里的派发与台账结果关联起来。

  timing.py [--since YYYY-MM-DD[THH:MM+08:00]] [--until ...]   # 默认近 30 天

1. 按「派发前主会话读了多少」分桶，看侦察 / 施工的一次通过、最终通过、轮次、手修、非通过原因：
   判断派早了会不会因为没摸清而返工，派晚了有没有换来更好的结果。
2. 按 delegate-nudge 的规则（仓库 hooks/posttool_delegate_nudge.py）在三端主会话上复算提醒点，统计提醒后
   20 次调用内是否派发、派出去的结果，以及没派、继续自己读了多少次——用来调阈值并定位漏派。
3. 列出窗口内累计只读 ≥60 次却全程 0 次派发的主会话（按宿主与 Lead 模型），供专项复盘和每周 agent-retro 查漏派。
读取口径和 hook 一致：派发或写操作清零；Skill / update_steps 等元工具不计。只统计主会话（排除子代理与 dispatch 无头会话）。
"""
import argparse
import collections
import datetime as dt
import glob
import importlib.util
import json
import os
import re

HERE = os.path.dirname(os.path.realpath(__file__))


def _load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HOOK = os.environ.get("NUDGE_HOOK") or os.path.join(HERE, "..", "..", "..", "hooks", "posttool_delegate_nudge.py")
nudge = _load_mod("nudge", HOOK)
ledger = _load_mod("ledger", os.path.join(HERE, "ledger.py"))
AGY_PATH = os.path.join(HERE, "..", "..", "agent-retro", "scripts", "agy_log.py")
agy = _load_mod("agy_log", AGY_PATH) if os.path.isfile(AGY_PATH) else None

FOLLOW = 20
HEAVY_READS = 60
SKIP_USER = ("<", "[Request", "Base directory for this skill", "This session is being continued",
             "Delegated task", "# AGENTS.md", "# 方案评审任务", "# 审查任务", "# 任务 ", "Context handoff", "[Historical")


def _iso_ts(s):
    if not isinstance(s, str) or not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def load_records():
    recs = ledger.load()
    idx, bytask = [], collections.defaultdict(list)
    for r in recs:
        if r.get("stage") in ("审查", "评审"):  # 审查 / 评审轮单独统计，不算施工返工
            continue
        tid = ledger.task_of(r)
        bytask[tid].append(r)
        m = re.search(r"(\d{8}-\d{6})-\w+?-(.+)$", os.path.basename((r.get("run") or "").rstrip("/")))
        if m:
            label = re.sub(r"-r\d+$", "", m.group(2))
            idx.append((dt.datetime.strptime(m.group(1), "%Y%m%d-%H%M%S"), label, r, tid))
    return idx, bytask


def outcome(idx, bytask, label, when):
    cand = [(tid, r) for t, l, r, tid in idx if l == label and abs((t - when).total_seconds()) < 900]
    if not cand:
        return None
    tid = cand[0][0]
    rs = bytask[tid]
    v = [z.get("verdict") for z in rs]
    if not v[-1]:
        return None
    return dict(tid=tid, date=rs[0].get("date"), rounds=len(rs),
                onepass=len(rs) == 1 and v[0] == "pass" and not rs[0].get("hand_fixed"),
                final=v[-1] == "pass", hand=any(z.get("hand_fixed") for z in rs),
                cause=[z["cause"] for z in rs if z.get("cause")],
                lead=ledger.lead_of(rs))


def iter_main_sessions(since_ts, until_ts, agy_extra=None, retro_cuts=None):
    """产出三端主会话：(src, host, lead_model, first_user, [(ts_float, tool_name, tool_input), ...])"""
    delegated = ledger.delegated_ids()
    cuts = retro_cuts or {}

    # 1. Claude Code
    claude_dir = os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
    for p in glob.glob(glob.escape(claude_dir) + "/projects/*/*.jsonl"):
        try:
            if os.path.getmtime(p) < since_ts:
                continue
        except OSError:
            continue
        sid = os.path.basename(p)[:-6]
        if sid in delegated["claude"]:
            continue
        cut = min(until_ts, cuts.get(p, float("inf")))
        if cut <= since_ts:
            continue
        src = "cl:" + os.path.basename(p)[:8]
        ev, model, first_user, skip = [], "claude", "", False
        for line in open(p, encoding="utf-8", errors="replace"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("type") == "user" and d.get("entrypoint") == "sdk-cli":
                skip = True
                break
            if ledger.is_bot_cwd(d.get("cwd")):
                skip = True
                break
            if d.get("isSidechain"):
                continue
            msg = d.get("message") or {}
            c = msg.get("content")
            if d.get("type") == "user" and not ev and not d.get("isMeta"):
                ut0 = c if isinstance(c, str) else " ".join(b.get("text", "") for b in (c or []) if isinstance(b, dict) and b.get("type") == "text")
                if ut0.lstrip().startswith(ledger.NON_LEAD_USER):
                    skip = True
                    break
            x = _iso_ts(d.get("timestamp"))
            if x is None or not (since_ts <= x < cut):
                continue
            if d.get("type") == "user" and not first_user and not d.get("isMeta"):
                ut = c if isinstance(c, str) else " ".join(b.get("text", "") for b in (c or []) if isinstance(b, dict))
                ut = ut.strip()
                if ut and not ut.startswith(SKIP_USER):
                    first_user = ut[:80].replace("\n", " ")
            if d.get("type") != "assistant":
                continue
            if msg.get("model"):
                model = msg["model"]
            if not isinstance(c, list):
                continue
            for b in c:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    ev.append((x, b.get("name") or "?", b.get("input") or {}))
        if ev and not skip:
            yield src, "claude", model, first_user, ev

    # 2. Codex 交互式主会话
    codex_dir = os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")
    for pat in ("sessions/**/rollout-*.jsonl", "archived_sessions/rollout-*.jsonl"):
        for p in glob.glob(os.path.join(glob.escape(codex_dir), pat), recursive=True):
            try:
                if os.path.getmtime(p) < since_ts:
                    continue
            except OSError:
                continue
            cut = min(until_ts, cuts.get(p, float("inf")))
            if cut <= since_ts:
                continue
            src = "cx:" + os.path.basename(p)[-18:-6]
            ev, model, first_user, skip = [], "codex", "", False
            for line in open(p, encoding="utf-8", errors="replace"):
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                pl = d.get("payload") or {}
                if d.get("type") == "session_meta":
                    sid = pl.get("id") or pl.get("session_id") or ""
                    msrc = pl.get("source")
                    if (sid in delegated["codex"] or msrc == "exec" or pl.get("parent_thread_id")
                            or ledger.is_bot_cwd(pl.get("cwd")) or (isinstance(msrc, dict) and "subagent" in msrc)):
                        skip = True
                        break
                    if pl.get("model"):
                        model = pl["model"]
                elif d.get("type") == "response_item" and pl.get("type") == "message" and pl.get("role") == "user" and not ev:
                    cnt0 = pl.get("content")
                    ut0 = cnt0 if isinstance(cnt0, str) else " ".join(b.get("text", "") for b in (cnt0 or []) if isinstance(b, dict))
                    if ut0.lstrip().startswith(ledger.NON_LEAD_USER):
                        skip = True
                        break
                elif d.get("type") == "turn_context" and pl.get("model"):
                    model = pl["model"]
                x = _iso_ts(d.get("timestamp"))
                if x is None or not (since_ts <= x < cut) or d.get("type") != "response_item":
                    continue
                pt = pl.get("type")
                if pt == "message" and pl.get("role") == "user" and not first_user:
                    cnt = pl.get("content")
                    ut = cnt if isinstance(cnt, str) else " ".join(b.get("text", "") for b in (cnt or []) if isinstance(b, dict))
                    ut = ut.strip()
                    if ut and not ut.startswith(SKIP_USER):
                        first_user = ut[:80].replace("\n", " ")
                elif pt in ("function_call", "custom_tool_call", "local_shell_call"):
                    ev.append((x, pl.get("name") or pt, pl))
            if ev and not skip:
                yield src, "codex", model, first_user, ev

    # 3. Antigravity（agy）主会话
    if agy is not None:
        for brain in agy.brain_dirs(ledger.configured_agy_brains(agy_extra)):
            meta = agy.summaries(brain)
            for cid, p in agy.conversations(brain):
                try:
                    if os.path.getmtime(p) < since_ts:
                        continue
                except OSError:
                    continue
                m_info = meta.get(cid) or {}
                if cid in delegated["agy"] or m_info.get("depth", 0) > 0 or any(ledger.is_bot_cwd(w) for w in m_info.get("workspaces") or ()):
                    continue
                cut = min(until_ts, cuts.get(p, float("inf")))
                if cut <= since_ts:
                    continue
                src = "ag:" + cid[:8]
                ev, model, first_user, skip = [], "agy", "", False
                seen_steps = set()
                for line in open(p, encoding="utf-8", errors="replace"):
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(d, dict):
                        continue
                    t = d.get("type")
                    x = agy.ts(d)
                    if t == "USER_INPUT" and d.get("source") == "USER_EXPLICIT":
                        ut = agy.user_text(d.get("content"))
                        if not ev and (ut.startswith(ledger.NON_LEAD_USER)
                                       or (ut.startswith(ledger.DISPATCH_HEAD) and "派发时的工作区快照" in ut[:600])):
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
                        if d.get("model"):
                            model = d["model"]
                        if x is None or not (since_ts <= x < cut):
                            continue
                        for c in d.get("tool_calls") or []:
                            if isinstance(c, dict):
                                ev.append((x, c.get("name") or "?", c.get("args") if isinstance(c.get("args"), dict) else {}))
                if ev and not skip:
                    yield src, "agy", model, first_user, ev


def analyze(since_ts, until_ts=float("inf"), agy_extra=None, retro_cuts=None):
    idx, bytask = load_records()
    dispatches, nudges, seen = [], [], set()
    dispatched_sessions = 0
    missed_heavy = []
    sessions_by_host = collections.Counter()

    for src, host, model, first_user, ev in iter_main_sessions(since_ts, until_ts, agy_extra=agy_extra, retro_cuts=retro_cuts):
        sessions_by_host[host] += 1
        n = sess = max_streak = disp_cnt = 0
        pend = []
        for i, (x, name, inp) in enumerate(ev):
            k = nudge.kind(name, inp)
            cmds = nudge.extract_commands(name, inp)
            disp_cmds = [c for c in cmds if nudge.is_dispatch(c)]
            if k == "reset" and disp_cmds:
                disp_cnt += 1
                cmd = disp_cmds[0]
                m = re.search(r"dispatch\.sh[\"']?\s+\S+\s+\S+\s+(\S+)\s+(\S+)", cmd)
                o = None
                if m and "RESUME=" not in cmd and "TASK=" not in cmd and "REVIEW=" not in cmd and "STAGE=评审" not in cmd:
                    when = dt.datetime.fromtimestamp(x)
                    o = outcome(idx, bytask, m.group(2).strip("\"'"), when)
                    if o and o["tid"] not in seen:
                        seen.add(o["tid"])
                        dispatches.append(dict(o, kind=m.group(1).strip("\"'"), since=n, sess=sess, host=host, src=src))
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
            if n % nudge.THRESHOLD == 0:
                p = dict(at=i, result=None, o=None, after=None, host=host, src=src)
                nudges.append(p); pend.append(p)
        for p in pend:
            if p["result"] is None:
                p["result"] = "end"; p["after"] = len(ev) - p["at"]
        if disp_cnt > 0:
            dispatched_sessions += 1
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
            "threshold": nudge.THRESHOLD,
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
    }


def main():
    default_since = (dt.datetime.now().astimezone() - dt.timedelta(days=30)).isoformat(timespec="seconds")
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=default_since)
    ap.add_argument("--until")
    a = ap.parse_args()
    since_ts = _iso_ts(a.since)
    until_ts = _iso_ts(a.until) if a.until else float("inf")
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


if __name__ == "__main__":
    main()
