"""Read session transcripts and provenance from Claude Code, Codex, and Antigravity."""

from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from fnmatch import fnmatchcase
import glob
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import unquote, urlparse

from .paths import t3_userdata_dir


TRANSCRIPTS = ('transcript_full.jsonl', 'transcript.jsonl')
NON_RESULT = {'USER_INPUT', 'PLANNER_RESPONSE', 'SYSTEM_MESSAGE', 'CHECKPOINT'}
WRAPPERS = re.compile(r'<(t3_code_instructions|runtime_info|t3_context|pull_request_linking|assistant_citations|'
                      r'ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE)\b[^>]*>.*?</\1>', re.S)
STAMPS = re.compile(r'^(?:Created|Completed) At: .*(?:\n|$)', re.M)
EXIT = re.compile(r'\bexited with code (-?\d+)')
PATH_ARGS = ('Path', 'AbsolutePath', 'absolute_path', 'TargetFile')



@dataclass(frozen=True)
class AgySummary:
    workspaces: tuple[str, ...]
    cwd: str
    depth: int | None
    parent_id: str | None


@dataclass(frozen=True)
class DiscoveredSession:
    host: str
    path: Path
    session_id: str
    cwd: str = ""
    depth: int | None = None
    archived: bool = False


def parse_iso_ts(value) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _expanded_path(value: str | Path) -> Path:
    return Path(os.path.expandvars(value)).expanduser()


def agy_config_dirs(cfg) -> list[str] | None:
    """Read the configured path list, returning None for an invalid shape."""
    value = cfg.get("agy_brain_dirs") or []
    value = [value] if isinstance(value, str) else value
    return value if isinstance(value, list) and all(isinstance(item, str) for item in value) else None


def agy_brain_dirs(extra=(), *, include_t3: bool = True, t3_userdata: str | Path | None = None) -> list[str]:
    gemini = Path(os.environ.get("GEMINI_HOME") or "~/.gemini").expanduser()
    candidates = sorted(str(path) for path in gemini.glob("*/brain"))
    for spec in (*(os.environ.get("AGY_BRAIN_DIRS") or "").split(os.pathsep), *extra):
        if spec:
            expanded = str(_expanded_path(spec))
            candidates.extend(sorted(glob.glob(expanded)) if glob.has_magic(expanded) else [expanded])
    if include_t3:
        userdata, _ = t3_userdata_dir(t3_userdata)
        candidates.extend(sorted(str(path) for path in userdata.glob("providers/antigravity/*/antigravity-acp/brain")))
    seen = set()
    result = []
    for path in candidates:
        real = os.path.realpath(path)
        if real not in seen and os.path.isdir(path):
            seen.add(real)
            result.append(path)
    return result


def _agy_summary_rows(uri: str) -> list[tuple]:
    columns = "conversation_id, workspace_uris, nesting_depth"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as connection:
        try:
            return connection.execute(f"SELECT {columns}, parent_conversation_id FROM conversation_summaries").fetchall()
        except sqlite3.OperationalError as error:
            if "no such column: parent_conversation_id" not in str(error):
                raise
            return connection.execute(f"SELECT {columns}, NULL FROM conversation_summaries").fetchall()


def agy_summaries(brain: str | Path) -> dict[str, AgySummary]:
    """Read SQLite summaries including live WAL data when present.

    SQLite may create its own WAL coordination files during a read-only query.
    """
    db = Path(brain).absolute().parent / "conversation_summaries.db"
    if not db.is_file():
        return {}
    uri = db.as_uri() + "?mode=ro"
    try:
        rows = _agy_summary_rows(uri)
    except sqlite3.Error:
        if os.path.lexists(db.with_name(db.name + "-wal")):
            return {}
        try:
            rows = _agy_summary_rows(uri + "&immutable=1")
        except sqlite3.Error:
            return {}

    summaries = {}
    for session_id, serialized, depth, parent_id in rows:
        try:
            uris = json.loads(serialized or "[]")
        except (TypeError, ValueError):
            uris = []
        workspaces = []
        cwd = ""
        for uri in uris if isinstance(uris, list) else ():
            if not isinstance(uri, str):
                continue
            try:
                path = unquote(urlparse(uri).path)
            except ValueError:
                continue
            if path:
                workspaces.append(path)
            if not cwd and uri.startswith("file:/"):
                cwd = path
        summaries[session_id] = AgySummary(tuple(workspaces), cwd, depth if isinstance(depth, int) else None,
                                          parent_id if isinstance(parent_id, str) else None)
    return summaries


def agy_conversations(brain: str | Path) -> Iterator[tuple[str, str]]:
    """Yield conversation IDs and preferred transcript paths."""
    try:
        names = sorted(os.listdir(brain))
    except OSError:
        return
    for cid in names:
        logs = os.path.join(brain, cid, '.system_generated', 'logs')
        for t in TRANSCRIPTS:
            p = os.path.join(logs, t)
            if os.path.isfile(p):
                yield cid, p
                break


def agy_user_text(content):
    """Strip request tags and harness-injected wrappers."""
    if not isinstance(content, str):
        return ''
    c = content
    m = re.search(r'<USER_REQUEST>(.*)</USER_REQUEST>', c, re.S) or re.search(r'<USER_REQUEST>(.*)', c, re.S)
    if m:
        c = m.group(1)
    m = re.search(r'<user_request>(.*)</user_request>', c, re.S)
    if m:
        c = m.group(1)
    return WRAPPERS.sub('', c).strip()


def agy_steps(path):
    """Yield (kind, timestamp, content, extra) for user, text, calls, and results.

    Pair results in order with the tool calls from the last planner response.
    """
    pending = []
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            t, x = d.get('type'), parse_iso_ts(d.get('created_at'))
            if t == 'USER_INPUT':
                pending = []
                if d.get('source') == 'USER_EXPLICIT':
                    yield 'user', x, agy_user_text(d.get('content')), None
            elif t == 'PLANNER_RESPONSE':
                calls = [c for c in d.get('tool_calls') or [] if isinstance(c, dict)]
                pending = list(calls)
                if isinstance(d.get('content'), str) and d['content'].strip():
                    yield 'text', x, d['content'], None
                for c in calls:
                    yield 'call', x, c.get('name') or '?', c.get('args') if isinstance(c.get('args'), dict) else {}
            elif t and t not in NON_RESULT:
                yield 'result', x, d, (pending.pop(0) if pending else None)


def agy_command(name, args):
    return args.get('CommandLine') if name == 'run_command' and isinstance(args.get('CommandLine'), str) else None


def agy_file_path(args):
    return next((args[k] for k in PATH_ARGS if isinstance(args.get(k), str)), None)


def agy_result_error(d, call):
    """Return the reported error or nonzero command exit, if any."""
    content = d.get('content') if isinstance(d.get('content'), str) else ''
    body = STAMPS.sub('', content).strip()
    code = d.get('exit_code')
    if not isinstance(code, int) and (d.get('type') == 'RUN_COMMAND' or (call or {}).get('name') == 'run_command'):
        m = EXIT.search(body[:400])
        code = int(m.group(1)) if m else None
    bad_exit = isinstance(code, int) and code != 0
    if not (d.get('status') == 'ERROR' or d.get('type') == 'ERROR_MESSAGE' or bad_exit):
        return None
    err = d.get('error') if isinstance(d.get('error'), str) else ''
    txt = err or body
    return f'Exit code {code} {txt}' if bad_exit and not err else txt


def discover_claude(claude_dir: str | Path | None = None) -> Iterator[Path]:
    root = _expanded_path(claude_dir or os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
    yield from (path for path in sorted(root.glob("projects/*/*.jsonl")) if path.is_file())


def discover_codex(
    codex_dir: str | Path | None = None, *, include_archived: bool = True,
) -> Iterator[tuple[Path, bool]]:
    root = _expanded_path(codex_dir or os.environ.get("CODEX_HOME") or "~/.codex")
    patterns = [("sessions/**/rollout-*.jsonl", False)]
    if include_archived:
        patterns.append(("archived_sessions/rollout-*.jsonl", True))
    seen = set()
    for pattern, archived in patterns:
        for path in sorted(root.glob(pattern)):
            real = os.path.realpath(path)
            if real not in seen and path.is_file():
                seen.add(real)
                yield path, archived


def _json_records(path: Path) -> Iterator[dict]:
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    yield record
    except OSError:
        return


def codex_session_meta(path: Path) -> dict:
    """Return normalized fields aggregated across all session_meta payloads, or an empty dict."""
    meta = None
    ids = set()
    for record in _json_records(path):
        payload = record.get("payload")
        if record.get("type") != "session_meta" or not isinstance(payload, dict):
            continue
        sid = payload.get("id") or payload.get("session_id") or ""
        cwd = payload.get("cwd") or ""
        source = payload.get("source")
        parent = payload.get("parent_thread_id")
        subagent = bool(parent or source == "exec" or isinstance(source, dict) and "subagent" in source)
        if sid:
            ids.add(sid)
        if meta is None:
            meta = {
                "id": sid,
                "ids": ids,
                "cwd": cwd,
                "source": source,
                "parent_thread_id": parent,
                "is_subagent": subagent,
                "is_bot": is_bot_cwd(cwd),
            }
        else:
            if not meta["id"] and sid:
                meta["id"] = sid
            if not meta["cwd"] and cwd:
                meta["cwd"] = cwd
            if subagent:
                meta["is_subagent"] = True
                if parent and not meta["parent_thread_id"]:
                    meta["parent_thread_id"] = parent
                if source is not None and not (meta["source"] == "exec" or isinstance(meta["source"], dict) and "subagent" in meta["source"]):
                    meta["source"] = source
            if is_bot_cwd(cwd):
                meta["is_bot"] = True
    return meta or {}


def claude_is_non_interactive(record: dict) -> bool:
    return record.get("entrypoint") == "sdk-cli" or bool(record.get("isSidechain"))


def discover_sessions(
    *, claude_dir=None, codex_dir=None, agy_extra=(), include_t3=True, t3_userdata=None, include_archived=True,
) -> Iterator[DiscoveredSession]:
    """Discover transcripts and attach metadata without applying session exclusion policy."""
    for path in discover_claude(claude_dir):
        records = _json_records(path)
        with closing(records):
            meta = next((record for record in records if record.get("sessionId") or record.get("cwd")), {})
        yield DiscoveredSession("claude", path, meta.get("sessionId") or path.stem, meta.get("cwd") or "")
    for path, archived in discover_codex(codex_dir, include_archived=include_archived):
        meta = codex_session_meta(path)
        yield DiscoveredSession("codex", path, meta.get("id") or path.stem, meta.get("cwd") or "", archived=archived)
    for brain in agy_brain_dirs(agy_extra, include_t3=include_t3, t3_userdata=t3_userdata):
        summaries = agy_summaries(brain)
        for session_id, transcript in agy_conversations(brain):
            summary = summaries.get(session_id)
            yield DiscoveredSession("agy", Path(transcript), session_id,
                                    summary.cwd if summary else "", summary.depth if summary else None)


def _first_dispatch_event(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            first = next((line for line in stream if line.strip()), "")
            try:
                event = json.loads(first)
            except ValueError:
                if not first.lstrip().startswith("{"):
                    return {}
                event, _ = json.JSONDecoder().raw_decode((first + stream.read()).lstrip())
    except (OSError, ValueError):
        return {}
    return event if isinstance(event, dict) else {}


def delegated_ids(roots) -> set[tuple[str, str]]:
    """Read dispatch runs directories and collect native backend/session IDs."""
    found = set()
    for root in roots:
        for run in _expanded_path(root).glob("*/"):
            try:
                lines = (run / "meta").read_text(encoding="utf-8", errors="replace").splitlines()
                meta = dict(line.split("=", 1) for line in lines if "=" in line)
            except OSError:
                meta = {}
            backend = meta.get("backend") or "codex"
            if backend in ("codex", "agy", "claude") and meta.get("thread"):
                found.add((backend, meta["thread"]))
            event = _first_dispatch_event(run / "events.jsonl")
            candidates = [("agy", event.get("conversation_id")), ("claude", event.get("session_id"))]
            if event.get("type") == "thread.started":
                candidates.append(("codex", event.get("thread_id")))
            found.update((host, sid) for host, sid in candidates if isinstance(sid, str) and sid)
    return found


def is_bot_cwd(cwd: str, extra_globs=()) -> bool:
    """Match standard T3 bot workspace paths and any caller-supplied globs."""
    if not isinstance(cwd, str):
        return False
    normalized = cwd.replace("\\", "/")
    return any(fnmatchcase(normalized, pattern) for pattern in ("*/userdata/bots/*", *extra_globs))
