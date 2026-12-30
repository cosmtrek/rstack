#!/usr/bin/env python3
"""PostToolUse：主会话连续只读调用达到阈值时注入一次「委派提醒」，不拦截。
只指向全局委派约定，不点名执行方。派发（真正执行 dispatch.sh，cat / 读它不算）或写操作（改文件、git commit/push）清零。
同时供 agent-lead/scripts/timing.py 与 agent-retro/scripts/scan.py 复用，统一 Claude Code / Codex / Antigravity（agy）三端的只读计数口径。
出错一律静默放行。--selftest 用临时状态目录跑一遍，期望在第 N 次输出提醒。"""
import json, os, re, sys, time

THRESHOLD = int(os.environ.get("NUDGE_THRESHOLD", "25"))
WRITE = {
    # Claude Code
    "Edit", "Write", "NotebookEdit", "MultiEdit",
    # Antigravity (agy)
    "edit_file", "write_file", "replace_file_content", "multi_replace_file_content", "write_to_file",
    # Codex
    "apply_patch",
}
SKIP = {
    # Claude Code
    "Skill", "ToolSearch", "AskUserQuestion", "TodoWrite", "TaskCreate", "TaskUpdate", "mcp__t3-code__send_to_user",
    # Antigravity (agy)
    "update_steps", "ask_question", "manage_task", "tool_search", "schedule", "send_message",
    # Codex
    "update_plan", "request_user_input",
}
SHELL_TOOLS = {"Bash", "run_command", "exec", "exec_command", "shell", "shell_command", "bash", "local_shell_call"}
DELEGATE_TOOLS = {"mcp_t3-code_delegate_task", "mcp__t3-code__delegate_task", "delegate_task"}
RSTACK_HOME = os.path.expanduser(os.environ.get("RSTACK_HOME") or "~/.rstack")
STATE = os.path.expanduser(os.environ.get("NUDGE_STATE") or os.path.join(RSTACK_HOME, "state", "hooks", "nudge"))
LOG = os.path.join(RSTACK_HOME, "state", "hooks", "hits.jsonl")
# dispatch.sh 出现在命令执行位置才算派发：行首或 ; & | ( 之后，可带 VAR=值 / env / timeout N / bash / sh / exec / nohup 前缀，
# 路径可加引号（"$DG/dispatch.sh"）。cat / sed / grep 等把它当参数的不算。
COMMAND_PREFIX = (
    r"""(?:^|[;&|(])\s*(?:(?:env\s+)?(?:[A-Za-z_]\w*=(?:"[^"]*"|'[^']*'|[^\s;&|]*)\s+)*)"""
    r"""(?:(?:timeout\s+\S+|bash|sh|exec|nohup|time)\s+)*"""
)
DISPATCH = re.compile(
    COMMAND_PREFIX + r"""["']?[^\s;&|"'<>]*dispatch\.sh["']?(?=$|[\s;&|)])""", re.M)
QUOTED = r"""'[^']*'|"(?:[^"\\]|\\[\s\S])*"|\\[^\n]"""
DISPATCH_SEARCH = re.compile(
    rf"(?P<dispatch>{DISPATCH.pattern})|{QUOTED}|(?<![^\s;&|(])#[^\n]*", re.M)
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1.*?\n.*?^\s*\2\s*$", re.S | re.M)
CODEX_CMD = re.compile(r'\b(?:cmd|command)"?\s*:\s*("(?:[^"\\]|\\.)*")')


def _double_quoted_substitutions(quoted):
    """Extract executable $(...) bodies from a double-quoted shell token."""
    body = quoted[1:-1] if len(quoted) >= 2 and quoted[0] == quoted[-1] == '"' else quoted
    i, n = 0, len(body)
    while i < n:
        if body[i] == "\\":
            i += 2
            continue
        if body.startswith("$(", i) and not body.startswith("$((", i):
            start = i + 2
            i, depth, in_sq, in_dq = start, 1, False, False
            while i < n and depth > 0:
                ch = body[i]
                if in_sq:
                    if ch == "'":
                        in_sq = False
                elif in_dq:
                    if ch == "\\":
                        i += 1
                    elif ch == '"':
                        in_dq = False
                else:
                    if ch == "\\":
                        i += 1
                    elif ch == "'":
                        in_sq = True
                    elif ch == '"':
                        in_dq = True
                    elif ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                i += 1
            if depth == 0:
                yield body[start:i - 1]
            continue
        i += 1


def dispatch_sites(cmd):
    """Yield shell command positions that invoke dispatch.sh."""
    if not isinstance(cmd, str):
        return
    cmd = HEREDOC.sub("<<HEREDOC", cmd)
    for match in DISPATCH_SEARCH.finditer(cmd):
        if match.lastgroup == "dispatch":
            yield cmd, match
        elif match.group().startswith('"') and "$(" in match.group():
            for inner in _double_quoted_substitutions(match.group()):
                yield from dispatch_sites(inner)


def is_dispatch(cmd):
    return next(dispatch_sites(cmd), None) is not None


def extract_commands(name, inp):
    """提取三家宿主工具调用里的 shell 命令字符串列表。"""
    if name not in SHELL_TOOLS:
        return []
    if isinstance(inp, dict):
        for k in ("command", "CommandLine", "cmd"):
            if isinstance(inp.get(k), str):
                return [inp[k]]
        raw = inp.get("input") or inp.get("arguments") or ""
    elif isinstance(inp, str):
        raw = inp
    else:
        return []
    if not isinstance(raw, str) or not raw:
        return []
    out = []
    for m in CODEX_CMD.finditer(raw):
        try:
            out.append(json.loads(m.group(1)))
        except ValueError:
            pass
    return out or [raw]


MSG = ("[委派提醒] 本会话从上次派发或写操作以来已连续 {n} 次只读调用。"
       "按全局约定「读得多、改得多的活派出去」重新判断一次：剩下的取证还要读很多，就按约定的委派方式派出去"
       "（含 ≥2 个独立切面时默认同回合拆 2～4 路并发侦察）；几步内能收尾就继续。不用回复这条提醒。")
MSG_HIGH = ("[委派提醒·升级] 本会话已连续 {n} 次只读调用且未派发，主会话继续深读的上下文成本极高。"
            "除非明确只需最后 2～3 步收尾或属不可派发场景（如纯多模态/网页检索/无代码仓操作），否则立刻停止继续翻查，按全局委派约定把剩余取证拆成 1～4 路并发派出去。"
            "不用回复这条提醒。")


def _message(n):
    return (MSG_HIGH if n >= THRESHOLD * 2 else MSG).format(n=n)


def kind(name, inp):
    cmds = extract_commands(name, inp)
    if name in DELEGATE_TOOLS or any(is_dispatch(c) for c in cmds):
        return "reset"
    s = json.dumps(inp, ensure_ascii=False) if not isinstance(inp, str) else inp
    if name in WRITE or any(re.search(r"\bgit\s+(commit|push)\b", c) for c in cmds) or (not cmds and re.search(r"\bgit\s+(commit|push)\b", s)):
        return "reset"
    if name in SKIP:
        return "skip"
    return "read"


def _read_state(path):
    """返回 (count, nudged_bucket)。兼容旧的单整数格式。"""
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read().strip()
        if "," in raw:
            a, b = raw.split(",", 1)
            return int(a), int(b)
        n = int(raw or 0)
        return n, n // THRESHOLD
    except (OSError, ValueError):
        return 0, 0


def _write_state(path, count, bucket):
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"{count},{bucket}")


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
        n, bucket = _read_state(path)
        cur_bucket = n // THRESHOLD
        if n >= THRESHOLD and cur_bucket > bucket:
            _write_state(path, n, cur_bucket)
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
        if k != "skip":
            n, bucket = _read_state(path)
            if k == "reset":
                _write_state(path, 0, 0)
            else:
                _write_state(path, n + 1, bucket)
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
    n, _ = _read_state(path)
    n = 0 if k == "reset" else n + 1
    _write_state(path, n, n // THRESHOLD)
    if n and n % THRESHOLD == 0:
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
