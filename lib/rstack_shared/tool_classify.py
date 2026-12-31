"""Stateless tool classification for Claude Code, Codex, and Antigravity."""

import json
import os
import re


DEFAULT_THRESHOLD = 25


def get_threshold() -> int:
    """Read the nudge threshold from the current environment."""
    return int(os.environ.get("NUDGE_THRESHOLD", str(DEFAULT_THRESHOLD)))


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

# Match dispatch.sh in shell execution positions, excluding quoted text and comments.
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
    """Extract shell command strings from the three harness tool formats."""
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
