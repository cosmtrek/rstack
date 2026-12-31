#!/usr/bin/env python3
"""PostToolUse：主会话连续只读调用达到阈值时注入一次「委派提醒」，不拦截。
只指向全局委派约定，不点名执行方。派发（真正执行 dispatch.sh，cat / 读它不算）或写操作（改文件、git commit/push）清零。
同时供 agent-lead/scripts/timing.py 与 agent-retro/scripts/scan.py 复用，统一 Claude Code / Codex / Antigravity（agy）三端的只读计数口径。
出错一律静默放行。--selftest 用临时状态目录跑一遍，期望在第 N 次输出提醒。"""
import json, os, re, sys, time
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.rstack_shared.tool_classify import (
    DEFAULT_THRESHOLD,
    DELEGATE_TOOLS,
    SHELL_TOOLS,
    SKIP,
    WRITE,
    dispatch_sites,
    extract_commands,
    get_threshold,
    is_dispatch,
    kind,
)

THRESHOLD = get_threshold()
RSTACK_HOME = os.path.expanduser(os.environ.get("RSTACK_HOME") or "~/.rstack")
STATE = os.path.expanduser(os.environ.get("NUDGE_STATE") or os.path.join(RSTACK_HOME, "state", "hooks", "nudge"))
LOG = os.path.join(RSTACK_HOME, "state", "hooks", "hits.jsonl")

MSG = ("[委派提醒] 本会话从上次派发或写操作以来已连续 {n} 次只读调用。"
       "按全局约定「读得多、改得多的活派出去」重新判断一次：剩下的取证还要读很多，就按约定的委派方式派出去"
       "（含 ≥2 个独立切面时默认同回合拆 2～4 路并发侦察）；几步内能收尾就继续。不用回复这条提醒。")


def _message(n):
    return MSG.format(n=n)


def _read_state(path):
    """返回 (count, nudged)。兼容旧的单整数和多档计数格式。"""
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read().strip()
        if "," in raw:
            a, b = raw.split(",", 1)
            return int(a), int(int(b) > 0)
        n = int(raw or 0)
        return n, int(n >= THRESHOLD)
    except (OSError, ValueError):
        return 0, 0


def _write_state(path, count, nudged):
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"{count},{nudged}")


def _log_hit(sid, n, host=None):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "rule": "delegate-nudge",
             "decision": "context", "session": sid, "count": n}
    if host:
        entry["host"] = host
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _main_agy(d, selftest=False):
    sid = re.sub(r"[^\w-]", "", d.get("conversationId") or "")
    if not sid:
        print("{}")
        return
    os.umask(0o077)
    os.makedirs(STATE, exist_ok=True)
    path = os.path.join(STATE, f"agy-{sid}")
    event = d.get("hookEventName") or ""
    if event == "PreInvocation":
        n, nudged = _read_state(path)
        if n >= THRESHOLD and not nudged:
            _write_state(path, n, 1)
            if not selftest:
                _log_hit(sid, n, host="agy")
            print(json.dumps({
                "injectSteps": [{"systemMessage": {"systemMessage": _message(n)}}]
            }, ensure_ascii=False))
            return
        print("{}")
        return
    if event == "PostToolUse" or isinstance(d.get("toolCall"), dict):
        tc = d.get("toolCall") or {}
        k = kind(tc.get("name", ""), tc.get("args") or {})
        if k == "reset":
            _write_state(path, 0, 0)
        elif k == "read":
            n, nudged = _read_state(path)
            _write_state(path, n + 1, nudged)
        print("{}")
        return
    print("{}")


def main(selftest=False):
    d = json.load(sys.stdin)
    is_agy = "conversationId" in d or isinstance(d.get("toolCall"), dict)
    if os.environ.get("RSTACK_DISPATCHED") == "1":
        if is_agy:
            print("{}")
        return
    if is_agy:
        _main_agy(d, selftest=selftest)
        return
    if d.get("agent_id"):  # 子代理不提醒
        return
    sid = re.sub(r"[^\w-]", "", d.get("session_id") or "")
    if not sid:
        return
    k = kind(d.get("tool_name", ""), d.get("tool_input") or {})
    if k == "skip":
        return
    os.umask(0o077)
    os.makedirs(STATE, exist_ok=True)
    path = os.path.join(STATE, sid)
    if k == "reset":
        _write_state(path, 0, 0)
        return
    n, nudged = _read_state(path)
    n += 1
    _write_state(path, n, int(nudged or n >= THRESHOLD))
    if n >= THRESHOLD and not nudged:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                 "additionalContext": _message(n)}}, ensure_ascii=False))
        if not selftest:
            _log_hit(sid, n)


if __name__ == "__main__":
    try:
        main(selftest="--selftest" in sys.argv)
    except Exception:
        pass
    sys.exit(0)
