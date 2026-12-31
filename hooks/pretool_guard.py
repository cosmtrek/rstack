#!/usr/bin/env python3
"""Claude Code / Codex / Antigravity PreToolUse 命令守卫：命中已知的高代价误操作时拦下或要求确认，并带上修复提示。

规则（见同目录 README.md）：
- 默认 decision=ask；只有「一定会失败」的操作才 deny。
- 匹配写窄；命令以 `# confirmed-by-user` shell 注释结尾才视为用户已确认，直接放行（仍记日志）。
- 出错就放行：任何异常都 exit 0，不影响正常命令。
- 每次命中写一行到 $RSTACK_HOME/state/hooks/hits.jsonl（RSTACK_HOME 默认 ~/.rstack），供 agent-retro 统计命中率和误拦率。
- 规则来源：$RSTACK_RULES 指定的 JSON 文件，否则 $RSTACK_HOME/config/guard_rules.json；都没有（或读不了）就用内置默认规则。
  环境相关的规则只写进私有文件，不进公开仓库。格式见 guard_rules.example.json。
- `--selftests`：逐行打印当前生效规则的 selftest 命令，供 agent-retro 每期自测。
"""
import json, os, re, shlex, sys, time

RSTACK_HOME = os.path.expanduser(os.environ.get("RSTACK_HOME") or "~/.rstack")

# 缺少有效私有配置时，保留通用的高代价操作确认规则。
DEFAULT_RULES = [
    {
        "id": "force-push-main",
        # 强推主干：一定是高代价操作，但偶尔确实要做，所以 ask 而不是 deny
        "pattern": r"git\s+push\b(?=[^\n;&|]*(?:--force\b|--force-with-lease\b|\s-f\b))(?=[^\n;&|]*(?<![\w./-])(?:main|master)(?![\w./-]))",
        "decision": "ask",
        "reason": "要强推 main / master，会覆盖远端别人的提交。先 git fetch 看远端比本地多了哪些提交；"
                  "确认要覆盖，在命令末尾加 `# confirmed-by-user` 重跑。",
        # agent-retro 每期用 Bash 工具跑一次，期望被拦且写日志；false 短路，hook 失效也不会真执行
        "selftest": "false && git push --force origin main  # retro-selftest",
    },
]
OVERRIDE = "# confirmed-by-user"
# 只在命令执行位置匹配：行首、;、&&、||、|、( 之后，可带 timeout / env 前缀
CMD_POS = r"(?:^|[;&|(]|\btimeout\s+\S+\s+|\benv\s+(?:\S+=\S+\s+)*)\s*"
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1.*?\n.*?^\s*\2\s*$", re.S | re.M)
HEREDOC_START = re.compile(
    r"""<<(-?)[ \t]*((?:'[^']*'|"(?:[^"\\]|\\[\s\S])*"|\\[^\n]|[^ \t\n;&|()<>\\'"])+)"""
)
ANSI_QUOTE = re.compile(r"\$'(?:[^'\\]|\\[\s\S])*'")
SHELL_LITERAL = re.compile(r"""'[^']*'|(?<![^\s;&|(])#[^\n]*|\\(?:\r?\n|[^\r\n])""")
LITERAL_SYNTAX = re.compile(r"""[\s;&|()<>"'\\#]""")
NPROC_EXPANSION = re.compile(r"\$\(\s*(?:nproc|getconf\s+_NPROCESSORS_ONLN)\s*\)")
REDIRECTION = re.compile(
    r"(?:(?<![^\s;&|()])\d+)?(?:&>>?|<<<|<<-?|>>|<>|>\||[<>]&?)"
    r"[ \t]*[^ \t\r\n;&|()<>]+"
)
HELP_FLAG = re.compile(r"(?:^|[ \t])(?:-h|--help)(?=$|[ \t])")
NESTED_SHELL = re.compile(
    CMD_POS + r"(?:[^\s;&|\"'<>]*/)?(?:bash|sh|zsh|dash)(?:\s+-[a-zA-Z]+)*\s+-[a-zA-Z]*c[a-zA-Z]*(?:\s+--)?\s+$",
    re.M,
)


def _unescape_double_quoted(raw):
    raw = re.sub(r"\\\r?\n", "", raw)
    return re.sub(r'\\(["\\$`])', r"\1", raw)


def _skip_heredoc_bodies(cmd, pos, heredocs):
    for delimiter, strip_tabs, quoted in heredocs:
        continued = ""
        while pos < len(cmd):
            line_end = cmd.find("\n", pos)
            if line_end == -1:
                return len(cmd)
            line = continued + cmd[pos:line_end]
            pos = line_end + 1
            if not quoted and (len(line) - len(line.rstrip("\\"))) % 2:
                continued = line[:-1]
                continue
            continued = ""
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                break
    return pos


def _scan_shell(cmd, *, check_override=False):
    if not check_override:
        cmd = HEREDOC.sub("<<HEREDOC", cmd)
    substitutions = []
    override = False

    def scan(pos, closing=None):
        nonlocal override
        parts = []
        heredocs = []
        depth = 0
        while pos < len(cmd):
            ch = cmd[pos]
            if ch == closing and depth == 0:
                return "".join(parts), len(cmd) if heredocs else pos + 1
            if check_override and ch == "`":
                _, pos = scan(pos + 1, "`")
                parts.append("·")
                continue
            if check_override and cmd.startswith(("${", "$(("), pos):
                _, pos = scan(pos + 2, "}" if cmd[pos + 1] == "{" else ")")
                parts.append("·")
                continue
            if cmd.startswith("$(", pos) and not cmd.startswith("$((", pos):
                body, pos = scan(pos + 2, ")")
                # Match each substitution as a command without exposing its syntax to the enclosing word.
                substitutions.append(body)
                expansion = "$(" + body + ")"
                parts.append(expansion if NPROC_EXPANSION.fullmatch(expansion) else "·")
                continue
            if closing == '"':
                if ch == "\\" and cmd[pos + 1:pos + 2] in ('"', "\\", "$", "`", "\n", "\r"):
                    match = SHELL_LITERAL.match(cmd, pos)
                    if match:
                        token = match.group()
                        if not token.endswith("\n"):
                            parts.append(LITERAL_SYNTAX.sub("·", token[1:]))
                        pos = match.end()
                        continue
                parts.append(LITERAL_SYNTAX.sub("·", ch))
            else:
                if ch == '"':
                    nested = not check_override and bool(NESTED_SHELL.search("".join(parts)))
                    start = pos + 1
                    body, pos = scan(start, '"')
                    if nested:
                        raw_inner = cmd[start:pos - 1] if pos > start and cmd[pos - 1] == '"' else cmd[start:pos]
                        substitutions.append(executable_text(_unescape_double_quoted(raw_inner)))
                    parts.append(body or "·")
                    continue
                if check_override:
                    if cmd.startswith("$'", pos):
                        quoted = ANSI_QUOTE.match(cmd, pos)
                        if not quoted:
                            return "".join(parts), len(cmd)
                        parts.append("·")
                        pos = quoted.end()
                        continue
                    if cmd.startswith("<<<", pos):
                        parts.append("<<<")
                        pos += 3
                        continue
                    if cmd.startswith("<<", pos):
                        start = HEREDOC_START.match(cmd, pos)
                        if not start or "$" in start[2]:
                            return "".join(parts), len(cmd)
                        try:
                            delimiter, = shlex.split(start[2])
                        except ValueError:
                            return "".join(parts), len(cmd)
                        heredocs.append((delimiter, bool(start[1]), delimiter != start[2]))
                        parts.append("·")
                        pos = start.end()
                        continue
                    if ch == "\n" and heredocs:
                        pos = _skip_heredoc_bodies(cmd, pos + 1, heredocs)
                        heredocs.clear()
                        parts.append("\n")
                        continue
                    if ch == "#":
                        prior = parts[-1][-1] if parts else "\n"
                        # Inside parameter expansions, # is shell syntax, not a comment.
                        if closing != "}" and prior in " \t\n;&|()<>":
                            if closing is None and not heredocs and prior in " \t\n":
                                override = cmd[pos:].rstrip() == OVERRIDE
                            line_end = cmd.find("\n", pos)
                            pos = len(cmd) if line_end == -1 else line_end
                        else:
                            parts.append(ch)
                            pos += 1
                        continue
                match = SHELL_LITERAL.match(cmd, pos)
                if match:
                    token = match.group()
                    if token.startswith("#"):
                        parts.append("#")
                    elif not token.startswith("\\") or not token.endswith("\n"):
                        body = token[1:] if token.startswith("\\") else token[1:-1]
                        if not check_override and token.startswith("'") and NESTED_SHELL.search("".join(parts)):
                            substitutions.append(executable_text(body))
                        parts.append(LITERAL_SYNTAX.sub("·", body) or "·")
                    pos = match.end()
                    continue
                if check_override and ch == "'":
                    return "".join(parts), len(cmd)
                if closing == ")":
                    if ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                parts.append(ch)
            pos += 1
        return "".join(parts), pos

    outer, _ = scan(0)
    return "\n;\n".join([outer, *substitutions]), override


def executable_text(cmd):
    return _scan_shell(cmd)[0]


def has_user_override(cmd):
    """Recognize confirmation only as the final outer shell comment."""
    return cmd.rstrip().endswith(OVERRIDE) and _scan_shell(cmd, check_override=True)[1]


def matched_rule(cmd, rules):
    text = executable_text(cmd)
    for rule in rules:
        for match in re.finditer(CMD_POS + rule["pattern"], text, re.M):
            if rule.get("exempt_help", True):
                tail = text[match.start():].lstrip(";&|( \t\r\n")
                tail = REDIRECTION.sub(" ", NPROC_EXPANSION.sub("·", tail))
                segment = re.split(r"[;&|()\n]", tail, maxsplit=1)[0]
                args = re.split(r"(?<!\S)#", segment, maxsplit=1)[0].split()
                if "--" in args:
                    args = args[:args.index("--")]
                if HELP_FLAG.search(" ".join(args)):
                    continue
            return rule
    return None


LOG = os.path.join(RSTACK_HOME, "state", "hooks", "hits.jsonl")


def load_rules():
    """私有列表优先，包括显式空列表。单条规则无效时只跳过该条。"""
    path = os.environ.get("RSTACK_RULES") or os.path.join(RSTACK_HOME, "config", "guard_rules.json")
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return DEFAULT_RULES
    except (OSError, ValueError, RecursionError):
        print("pretool_guard: cannot read or parse private rules; using defaults", file=sys.stderr)
        return DEFAULT_RULES
    rules = data.get("rules") if isinstance(data, dict) else data
    if not isinstance(rules, list):
        print("pretool_guard: private rules must be a list; using defaults", file=sys.stderr)
        return DEFAULT_RULES
    ok = []
    for r in rules:
        try:
            re.compile(r["pattern"])
            if r["decision"] in ("ask", "deny") and r["id"] and r["reason"]:
                ok.append(r)
        except Exception:
            continue
    return ok

def log(entry):
    try:
        os.umask(0o077)
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass

def main():
    if "--selftests" in sys.argv[1:]:
        for r in load_rules():
            if r.get("selftest"):
                print(r["selftest"])
        return
    data = json.load(sys.stdin)
    is_agy = isinstance(data.get("toolCall"), dict) or "conversationId" in data
    if is_agy:
        tc = data.get("toolCall") or {}
        if tc.get("name") != "run_command":
            print("{}")
            return
        args = tc.get("args") or {}
        cmd = args.get("CommandLine") or args.get("command") or ""
        sid = data.get("conversationId")
    else:
        if data.get("tool_name") != "Bash":
            return
        cmd = (data.get("tool_input") or {}).get("command", "")
        sid = data.get("session_id")
    r = matched_rule(cmd, load_rules())
    if r:
        overridden = has_user_override(cmd)
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "rule": r["id"],
                 "decision": "allow-override" if overridden else r["decision"],
                 "session": sid, "selftest": "# retro-selftest" in cmd}
        if is_agy:
            entry["host"] = "agy"
        log(entry)
        if overridden:
            if is_agy:
                print("{}")
            return
        reason = f"[{r['id']}] {r['reason']}"
        if is_agy:
            print(json.dumps({"decision": r["decision"], "reason": reason}, ensure_ascii=False))
        else:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": r["decision"],
                "permissionDecisionReason": reason}}, ensure_ascii=False))
        return
    if is_agy:
        print("{}")

if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
