"""Incremental readers for the three transcript formats."""
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex

from common import MARKER, dump, shared_sessions
from filter import scrub


RETRO_SKILLS = tuple(f"{name}-retro" for name in ("agent", "bot", "weekly"))
RETRO = re.compile(r"^(?:/(?:agent|bot|weekly)-retro(?=\s|$)|<command-name>/?(?:agent|bot|weekly)-retro</command-name>)")
RETRO_TOOL = re.compile(r"(?:^|/)(?:(?:agent|weekly)-retro/scripts/(?:scan|replay)\.py|bot-retro/scripts/scan\.py)$")
CODEX_EXEC_WRAPPER = re.compile(
    r"""(?m)^[ \t]*(?:(?:const|let)\s+\w+\s*=\s*|(?:text|notify)\(\s*)?(?:await\s+)?"""
    r"""tools\.exec_command\(\s*\{\s*cmd\s*:\s*(?P<quote>["'`])"""
    r"""(?P<command>(?:\\[\s\S]|(?!(?P=quote))[\s\S])*)(?P=quote)"""
)
SNAPSHOT_HEADING = "## 派发时的工作区快照（脚本自动采集，以此为准）"
DISPATCH = re.compile(
    r"^# (?:审查任务 [^\n]+|方案评审任务 [^\n]+|任务 [^\n]+（交付物：[^\n]+ · 阶段：[^\n]+）"
    r"|续派（任务 [^\n]+）\n\n?下面是自上次以来的变化或返工意见；原任务契约与约束仍然有效。)"
    r"\n\n" + re.escape(SNAPSHOT_HEADING)
)
AGY_DISPATCH = re.compile(
    r"^# (?:方案评审任务 [^\n]+|审查任务 [^\n]+|任务 [^\n]+（交付物：[^\n]+ · 阶段：[^\n]+）)\n\n"
    r"本次(?:评审|审查|任务)的完整材料和要求在 [^\n]+/prompt\.md，文件较长："
    r"先分段读到末尾，再按其中的要求(?:评审|审查|执行)。你的最后一条回复就是(?:评审|完整)?报告。"
)
BOT_PREFIX = '<bot_context readonly="true">'
SKIP_USER = ("<environment_context>", "<turn_aborted>", "<local-command-", "# AGENTS.md instructions",
             "<command-name>/dream</command-name>",
             "This session is being continued from a previous conversation", "Context handoff",
             # Another agent wrote this message through T3 (delegated tasks, thread messages), not the user.
             "[T3 Code: the agent in T3 thread ")


@dataclass(frozen=True)
class Session:
    source: str
    path: Path
    id: str = ""
    cwd: str = ""
    depth: object = None


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def valid_content(content):
    return isinstance(content, str) or (isinstance(content, list) and all(
        isinstance(block, dict) and (block.get("type") not in ("text", "input_text", "output_text")
                                     or isinstance(block.get("text"), str)) for block in content))


def valid_record(source, record):
    if not isinstance(record, dict) or not isinstance(record.get("type"), str):
        return False
    kind = record["type"]
    if source == "codex" and kind in ("session_meta", "event_msg", "response_item"):
        payload = record.get("payload")
        if not isinstance(payload, dict):
            return False
        if kind == "session_meta":
            return all(payload.get(key) is None or isinstance(payload[key], str) for key in ("id", "cwd"))
        subtype = payload.get("type")
        if not isinstance(subtype, str):
            return False
        if subtype == "message":
            return isinstance(payload.get("role"), str) and valid_content(payload.get("content"))
    if source == "claude" and kind in ("user", "assistant") and not record.get("isMeta"):
        message = record.get("message")
        if not isinstance(message, dict) or not valid_content(message.get("content")):
            return False
        if kind == "assistant" and isinstance(message["content"], list):
            return all(block.get("input") is None or isinstance(block["input"], dict)
                       for block in message["content"] if isinstance(block, dict) and block.get("type") == "tool_use")
    if source == "agy" and kind in ("USER_INPUT", "PLANNER_RESPONSE"):
        if record.get("content") is not None and not valid_content(record["content"]):
            return False
        calls = record.get("tool_calls")
        return calls is None or (isinstance(calls, list) and all(
            isinstance(call, dict) and (call.get("args") is None or isinstance(call["args"], dict)) for call in calls)
        )
    return True


def records(file, source):
    while line := file.readline():
        if not line.endswith(b"\n"):
            break
        try:
            record = json.loads(line)
        except (UnicodeError, ValueError):
            record = None
        yield file.tell(), record if valid_record(source, record) else None


def text(content):
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "\n".join(block["text"] for block in content
                         if isinstance(block, dict) and block.get("type") in ("text", "input_text", "output_text")
                         and isinstance(block.get("text"), str)).strip()
    return ""


def user_kind(raw, prefixes):
    value = shared_sessions.agy_user_text(raw)
    if value.splitlines()[:1] == [MARKER]:
        return "memory"
    if value.startswith((BOT_PREFIX, *prefixes)):
        return "t3-prefix"
    if RETRO.match(value):
        return "retro"
    if DISPATCH.match(value) or AGY_DISPATCH.match(value):
        return "dispatch-envelope"
    if value and not value.startswith(SKIP_USER):
        return "user"
    return ""


def retro_command(command, nested=False):
    if not isinstance(command, str):
        return False
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|\n")
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return False
    start = 0
    for end, token in enumerate(tokens + [";"]):
        if not token or any(character not in ";&|\n" for character in token):
            continue
        segment = tokens[start:end]
        start = end + 1
        while segment and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", segment[0]):
            segment = segment[1:]
        if not segment:
            continue
        executable = Path(segment[0]).name
        if RETRO_TOOL.search(segment[0]):
            return True
        if not re.fullmatch(r"python(?:3(?:\.\d+)?)?|bash|sh", executable):
            continue
        for index, arg in enumerate(segment[1:], 1):
            if arg in ("-c", "-lc"):
                if executable in ("bash", "sh") and not nested and index + 1 < len(segment):
                    if retro_command(segment[index + 1], nested=True):
                        return True
                break
            if not arg.startswith("-"):
                if RETRO_TOOL.search(arg):
                    return True
                break
    return False


def codex_retro_tool(payload):
    name = payload.get("name")
    if name not in ("exec", "exec_command", "shell", "shell_command", "bash"):
        return False
    arguments = payload.get("arguments") or payload.get("input")
    if name == "exec":
        return isinstance(arguments, str) and any(
            retro_command(match["command"]) for match in CODEX_EXEC_WRAPPER.finditer(arguments)
        )
    if isinstance(arguments, str):
        try:
            decoded = json.loads(arguments)
        except ValueError:
            return retro_command(arguments)
        arguments = decoded
    return isinstance(arguments, dict) and retro_command(arguments.get("cmd") or arguments.get("command"))


def events(source, data):
    """Return a turn event and its text. Treat tool uses as response boundaries."""
    kind = data.get("type")
    if source == "codex":
        if kind not in ("event_msg", "response_item"):
            return "", ""
        payload = data.get("payload") or {}
        kind2 = payload.get("type", "")
        if kind == "event_msg":
            return {"task_started": "start", "task_complete": "end",
                    "turn_aborted": "abort"}.get(kind2, ""), ""
        if kind2 == "message":
            content = text(payload.get("content"))
            if payload.get("role") == "user":
                return "user", content
            if payload.get("role") == "assistant" and payload.get("phase") != "commentary":
                return "answer", content
        if kind2.endswith("_call"):
            return ("retro-tool" if codex_retro_tool(payload) else "tool"), ""
        return "", ""
    if source == "claude":
        if kind not in ("user", "assistant") or (kind == "user" and data.get("isMeta")):
            return "", ""
        message = data.get("message") or {}
        content = message.get("content")
        blocks = content if isinstance(content, list) else []
        if kind == "user":
            return "user", text(content)
        if kind == "assistant":
            calls = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
            if calls or message.get("stop_reason") == "tool_use":
                return ("retro-tool" if any((b.get("name") == "Bash"
                                             and retro_command((b.get("input") or {}).get("command")))
                                            or (b.get("name") == "Skill" and (b.get("input") or {}).get("skill")
                                                in RETRO_SKILLS)
                                            for b in calls) else "tool"), ""
            return "answer", text(content)
        return "", ""
    if kind == "USER_INPUT":
        return ("user", text(data.get("content"))) if data.get("source") == "USER_EXPLICIT" else ("abort", "")
    if kind == "PLANNER_RESPONSE":
        calls = data.get("tool_calls") or []
        if calls:
            return ("retro-tool" if any(isinstance(c, dict) and c.get("name") == "run_command"
                                        and retro_command((c.get("args") or {}).get("CommandLine"))
                                        for c in calls) else "tool"), ""
        if data.get("status") in (None, "DONE"):
            return "answer", text(data.get("content"))
    return "", ""


def fingerprint(file, offset):
    file.seek(0)
    head = file.read(min(512, offset))
    file.seek(max(0, offset - 2048))
    tail = file.read(min(2048, offset))
    digest = sha256(head + tail).hexdigest()
    return digest[:12] + "." + digest[12:24]


def read_session(session, previous, prefixes):
    with session.path.open("rb") as file:
        stat = os.fstat(file.fileno())
        source = session.source
        first = next((record for _, record in records(file, source) if record is not None), {})
        payload = first["payload"] if source == "codex" and first.get("type") == "session_meta" else {}
        native_id = payload.get("id") if source == "codex" else first.get("sessionId")
        native_cwd = payload.get("cwd") if source == "codex" else first.get("cwd")
        sid = session.id or (native_id if isinstance(native_id, str) and native_id else session.path.stem)
        cwd = session.cwd or (native_cwd if isinstance(native_cwd, str) else "") or previous.get("cwd", "")
        if source == "agy" and not isinstance(session.depth, int):
            return sid, "agy-unknown", {}, [], False
        if source == "agy" and session.depth > 0:
            return sid, "agy-subagent", {}, [], False
        if source == "codex" and isinstance(payload.get("source"), dict) and "subagent" in payload["source"]:
            return sid, "codex-subagent", {}, [], False
        if source == "codex" and payload.get("source") == "exec":
            return sid, "codex-headless", {}, [], False
        if source == "claude" and (first.get("isSidechain") or session.path.parent.name == "subagents"):
            return sid, "claude-sidechain", {}, [], False
        identity = [stat.st_dev, stat.st_ino]
        offset = previous.get("offset", 0)
        same = previous.get("inode") == identity and offset <= stat.st_size
        if offset and (not same or fingerprint(file, offset) != previous.get("fingerprint")):
            offset = 0
        seen = set(previous.get("seen", ()))
        state = {"source": source, "id": sid, "path": str(session.path), "inode": identity,
                 "cwd": cwd, "offset": offset, "context": previous.get("context") if offset else None}
        pending_users = []
        answer = None
        turns = []
        modern = previous.get("explicit_end", False) if offset else False

        def finish(end=None):
            if not pending_users or answer is None:
                return
            end = end if end is not None else answer[0]
            positions = {}
            for user, when, event_id, message_offset in pending_users:
                durable_source = (event_id,) if event_id else (when, user)
                occurrence = positions.get(durable_source, 0)
                positions[durable_source] = occurrence + 1
                digest = sha256(dump(durable_source + ((occurrence,) if occurrence else ())).encode()).hexdigest()
                key = source + ":" + scrub(sid) + ":" + digest[:12] + "." + digest[12:24]
                turn = {"key": key, "time": when, "user": user, "answer": answer[1],
                        "offset": end, "message_offset": message_offset}
                if key not in seen:
                    turns.append(turn)
                    seen.add(key)
                state.update(offset=end, context=turn)

        start_fingerprint = fingerprint(file, offset)
        file.seek(offset)
        last_read = offset
        corrupt_records = 0
        corrupt_offsets = []
        for end, data in records(file, source):
            last_read = end
            if end > stat.st_size:
                break
            if data is None:
                corrupt_records += 1
                if len(corrupt_offsets) < 20:
                    corrupt_offsets.append(end)
                pending_users.clear()
                answer = None
                continue
            if not state["cwd"] and source != "codex" and isinstance(data.get("cwd"), str):
                state["cwd"] = data["cwd"]
            if source == "claude" and data.get("isSidechain"):
                # Sidechain events embedded in a main transcript never enter its turns.
                continue
            kind, body = events(source, data)
            if source == "claude" and data.get("type") == "user" and data.get("entrypoint") == "sdk-cli":
                return sid, "claude-headless", {}, [], False
            if kind == "retro-tool":
                return sid, "retro", {}, [], False
            if kind == "start":
                modern = True
                pending_users.clear()
                answer = None
            elif kind == "user":
                category = user_kind(body, prefixes)
                if category and category != "user":
                    return sid, category, {}, [], False
                if category:
                    if (source != "codex" or not modern) and answer is not None:
                        finish()
                        pending_users.clear()
                    clean = scrub(shared_sessions.agy_user_text(body))
                    when = timestamp(data.get("timestamp") or data.get("created_at"))
                    event_id = data.get("uuid") or data.get("id")
                    if not event_id and source == "codex" and isinstance(data.get("payload"), dict):
                        event_id = data["payload"].get("id")
                    pending_users.append((clean, when, scrub(event_id) if isinstance(event_id, str) else None, end))
                    answer = None
            elif kind == "answer" and body and pending_users:
                answer = end, scrub(body)
            elif kind == "end":
                finish(end)
                pending_users.clear()
                answer = None
            elif kind in ("tool", "abort"):
                answer = None
                if kind == "abort":
                    pending_users.clear()
        if source != "codex" or not modern:
            finish()
        for turn in turns:
            turn["fingerprint"] = fingerprint(file, turn["offset"])
        state.update(fingerprint=fingerprint(file, state["offset"]), seen=sorted(seen),
                     explicit_end=modern, size=stat.st_size, mtime_ns=stat.st_mtime_ns,
                     continued=bool(offset), start_offset=offset, start_fingerprint=start_fingerprint,
                     corrupt_records=corrupt_records, corrupt_offsets=corrupt_offsets)
        incomplete = bool(pending_users) and (answer is None or (source == "codex" and modern))
        return sid, "", state, turns, incomplete or last_read < stat.st_size
