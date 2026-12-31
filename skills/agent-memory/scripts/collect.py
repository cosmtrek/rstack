"""Discover transcripts, resolve topic ownership, and enforce provenance exclusions."""
from collections import Counter
from contextlib import closing
from fnmatch import fnmatchcase
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import unquote, urlsplit

from common import MemoryError, inspect_git
from filter import clean, scrub
from sessions import AGY, Session, read_session


# Bot workspaces in any T3 home, including dev and test homes the bot database lookup does not cover.
# Their transcripts are bot runs with bot prompts and test data, not the user's own conversations.
BOT_WORKSPACES = ["*/userdata/bots/*"]
PROVIDERS = {"claudeAgent": "claude", "codex": "codex", "antigravity": "agy"}


def t3_userdata_path(config):
    t3_override = config.get("t3_userdata") or os.environ.get("T3_USERDATA")
    t3_path = path(t3_override or str(path(os.environ.get("T3CODE_HOME") or "~/.t3") / "userdata"))
    return t3_path, bool(t3_override)


def path(value):
    expanded = Path(os.path.expandvars(value)).expanduser()
    try:
        return expanded.resolve()
    except OSError:
        return Path(os.path.normpath(str(expanded)))


def readonly(db, suffix=""):
    return closing(sqlite3.connect(db.as_uri() + "?mode=ro" + suffix, uri=True, timeout=2))


def agy_meta(brain):
    db = Path(brain).parent / "conversation_summaries.db"
    rows = []
    for suffix in ("", "&immutable=1"):
        if suffix and db.with_name(db.name + "-wal").exists():
            break
        try:
            with readonly(db, suffix) as connection:
                rows = connection.execute(
                    "SELECT conversation_id, workspace_uris, nesting_depth, parent_conversation_id "
                    "FROM conversation_summaries"
                ).fetchall()
            break
        except sqlite3.Error:
            continue
    result = {}
    for sid, serialized, depth, _parent in rows:
        try:
            uris = json.loads(serialized or "[]")
            cwd = next((unquote(urlsplit(u).path) for u in uris
                        if isinstance(u, str) and u.startswith("file:/")), "")
        except (TypeError, ValueError):
            cwd = ""
        result[sid] = cwd, depth
    return result


def discover(config, t3_path):
    claude = path(config.get("claude_dir") or os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
    codex = path(config.get("codex_dir") or os.environ.get("CODEX_HOME") or "~/.codex")
    # Subagent transcripts are never distilled, and they reuse the parent's session id,
    # so reading them would only risk touching the parent's progress record.
    for file in claude.glob("projects/*/*.jsonl"):
        yield Session("claude", file)
    for pattern in ("sessions/**/rollout-*.jsonl", "archived_sessions/rollout-*.jsonl"):
        for file in codex.glob(pattern):
            yield Session("codex", file)
    provider_brains = t3_path.glob("providers/antigravity/*/antigravity-acp/brain")
    extra = [*config.get("agy_brain_dirs", ()), *(str(directory) for directory in provider_brains)]
    for brain in AGY.brain_dirs(extra):
        metadata = agy_meta(brain)
        for sid, file in AGY.conversations(brain):
            cwd, depth = metadata.get(sid, ("", None))
            yield Session("agy", Path(file), sid, cwd, depth)


def dispatch_ids(roots):
    found = set()
    for root in roots:
        for run in path(root).glob("*/"):
            try:
                meta = dict(line.split("=", 1) for line in
                            (run / "meta").read_text(errors="replace").splitlines() if "=" in line)
            except OSError:
                meta = {}
            backend = meta.get("backend")
            if backend in ("codex", "agy", "claude") and meta.get("thread"):
                found.add((backend, meta["thread"]))
            try:
                with (run / "events.jsonl").open() as events:
                    first = events.readline()
                    try:
                        event = json.loads(first)
                    except ValueError:
                        if backend in ("agy", "claude") or "-agy-" in run.name or "-claude-" in run.name:
                            event = json.loads(first + events.read())
                        else:
                            continue
                if isinstance(event, dict):
                    if event.get("type") == "thread.started" and event.get("thread_id"):
                        found.add(("codex", event["thread_id"]))
                    if event.get("conversation_id"):
                        found.add(("agy", event["conversation_id"]))
                    if event.get("session_id") and (backend == "claude" or "-claude-" in run.name):
                        found.add(("claude", event["session_id"]))
            except (OSError, UnicodeError, ValueError):
                continue
    return found


class BotSessions:
    def __init__(self, root, configured):
        self.root = root
        self.active = configured or root.exists()
        self.reliable = True
        self.native = set()
        self.possible = None
        if not self.active:
            return
        ids = None
        try:
            with readonly(root / "bots" / "bots.sqlite") as connection:
                ids = {row[0] for row in connection.execute("SELECT thread_id FROM threads")}
                for work, memory, state in connection.execute(
                        "SELECT work_thread_id, memory_thread_id, memory_state FROM bots"):
                    run = (json.loads(state or "{}").get("run") or {}).get("threadId")
                    ids.update(value for value in (work, memory, run) if value)
        except (sqlite3.Error, ValueError, AttributeError):
            self.reliable = False
            ids = None
        try:
            with readonly(root / "statev2.sqlite") as connection:
                rows = connection.execute(
                    "SELECT thread_id, provider, json_extract(payload_json, '$.nativeThreadRef.nativeId') "
                    "FROM orchestration_v2_projection_provider_threads"
                ).fetchall()
                bound = {r[0] for r in connection.execute(
                    "SELECT thread_id FROM orchestration_v2_projection_provider_session_bindings")}
            self.possible = {(PROVIDERS[provider], native) for _, provider, native in rows
                             if provider in PROVIDERS and isinstance(native, str) and native}
            if ids is not None:
                for thread, provider, native in rows:
                    if thread not in ids or provider not in PROVIDERS:
                        continue
                    if not isinstance(native, str) or not native:
                        raise MemoryError("T3 bot 线程缺少可识别的原生会话映射")
                    self.native.add((PROVIDERS[provider], native))
                if (ids & bound) - {r[0] for r in rows}:
                    raise MemoryError("T3 bot 已绑定 provider 的线程缺少原生映射")
        except sqlite3.Error as error:
            if "no such table" in str(error) or "no such column" in str(error):
                raise MemoryError("T3 SQLite 映射字段与契约不符") from None
            self.reliable = False

    def classify(self, source, sid, cwd):
        if not self.active:
            return ""
        if cwd and Path(cwd).is_absolute():
            try:
                relative = path(cwd).relative_to(self.root / "bots")
                if len(relative.parts) >= 2 and relative.parts[1] == "workspace":
                    return "t3-workspace"
            except ValueError:
                pass
        if (source, sid) in self.native:
            return "t3-bot"
        if not self.reliable and (self.possible is None or (source, sid) in self.possible):
            return "t3-pending"
        return ""


@lru_cache(maxsize=1024)
def live_repo(cwd):
    if not cwd:
        return "", ""
    try:
        if not Path(cwd).is_dir():
            return "", ""
    except OSError:
        return "", ""
    common = inspect_git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    top = inspect_git(cwd, "rev-parse", "--show-toplevel") if common else ""
    if not top:
        return "", ""
    root = str(Path(common).parent) if Path(common).name == ".git" else top
    return root, top


def remote_identity(remote, aliases):
    value = remote.strip()
    scp = re.fullmatch(r"(?:[^@/]+@)?([^:/]+):(.+)", value)
    if "://" in value:
        match = urlsplit(value)
        host = match.hostname or ""
        route = match.path
        if match.port and (match.scheme, match.port) not in (("https", 443), ("http", 80), ("ssh", 22)):
            host += ":" + str(match.port)
        if not host:
            return ""
    elif scp:
        host, route = scp.groups()
    else:
        return ""
    host = aliases.get(host.lower(), host.lower())
    return host + "/" + route.strip("/").removesuffix(".git")


def project_slug(value):
    if scrub(value) != value:
        return ""
    name = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:50].rstrip("-")
    return name if scrub(name) == name else ""


def assign_project(identity, remote, names, reserved):
    fingerprint = path_id(identity)
    if fingerprint in names:
        return names[fingerprint]
    parts = Path(identity).parts
    repo = project_slug(parts[-1]) or "project"
    owner = project_slug(parts[-2]) if remote and len(parts) > 2 else ""
    used = set(names.values()) | set(reserved)
    key = repo
    if key in used and owner:
        key = f"{owner[:29].rstrip('-')}-{repo}"
    if key in used or scrub(key) != key:
        digest = fingerprint.split(".")[0]
        key = f"{repo[:10].rstrip('-')}-{digest[:8]}"
        suffix = 2
        while key in used:
            key = f"{repo[:10].rstrip('-')}-{digest[:8]}-{suffix}"
            suffix += 1
    names[fingerprint] = key
    return key


def retarget_aliases(aliases, previous, current, canonical):
    """Flatten the changed repository's alias family onto its live key."""
    family = {previous, current}
    while True:
        related = {key for old, new in aliases.items() if {old, new} & family for key in (old, new)}
        if related <= family:
            break
        family.update(related)
    for key in family:
        aliases.pop(key, None)
    aliases.update((key, current) for key in sorted(family - canonical))


def topic_for(cwd, state, config):
    if not cwd or not Path(cwd).is_absolute():
        return "", ""
    roots = state.setdefault("paths", {})
    keys = state.setdefault("keys", {})
    root, top = live_repo(cwd)
    if not root:
        saved = {str(path(p)): str(path(r)) for p, r in config.get("worktree_roots", {}).items()}
        saved.update(roots)
        known = set(saved.values()) | {str(path(v)) for v in config.get("known_repos", [])}
        for repository in sorted(known):
            saved.setdefault(repository, repository)
            try:
                worktree_files = list((Path(repository) / ".git" / "worktrees").glob("*/gitdir"))
            except OSError:
                worktree_files = []
            for file in worktree_files:
                try:
                    worktree = Path(file.read_text().strip()).parent
                    saved[str(worktree)] = repository
                except OSError:
                    pass
        for prefix in sorted(saved, key=len, reverse=True):
            if cwd == prefix or cwd.startswith(prefix.rstrip("/") + "/"):
                root = saved[prefix]
                break
        try:
            cwd_exists = Path(cwd).exists()
        except OSError:
            cwd_exists = False
        if not root and not cwd_exists:
            matches = [p for p in known if Path(p).parent == Path(cwd).parent
                       and Path(cwd).name.startswith(Path(p).name + "-")]
            if len(matches) == 1:
                root = matches[0]
    if not root:
        return "", ""
    prior = keys.get(root)
    if prior and live_repo(root)[1] != root:
        roots[top or cwd] = root
        return prior, top or root
    remote = inspect_git(root, "config", "--get", "remote.origin.url")
    if not remote:
        remotes = inspect_git(root, "remote").splitlines()
        if remotes:
            remote = inspect_git(root, "config", "--get", "remote." + sorted(remotes)[0] + ".url")
    identity = remote_identity(remote, config.get("ssh_aliases", {})) if remote else ""
    key = assign_project(identity or root, bool(identity), state.setdefault("names", {}), keys.values())
    prior = keys.get(root)
    keys[root] = key
    if prior and (prior != key or state.get("topics")):
        retarget_aliases(state.setdefault("topics", {}), prior, key, set(keys.values()))
    roots[top or cwd] = root
    return key, top or root


def excluded_cwd(cwd, patterns):
    if not cwd or not Path(cwd).is_absolute():
        return False
    original = Path(os.path.normpath(cwd))
    try:
        resolved = original.resolve()
    except OSError:
        resolved = original
    return any(fnmatchcase(str(ancestor), pattern)
               for directory in {original, resolved} for ancestor in (directory, *directory.parents)
               for pattern in patterns)


def no_memory_status(cwd):
    """Return 'no-memory', 'unreadable', or '' for .no-memory ancestor checks."""
    if not cwd or not Path(cwd).is_absolute():
        return ""
    original = Path(os.path.normpath(cwd))
    unreadable = False
    try:
        resolved = original.resolve()
    except OSError:
        resolved = original
        unreadable = True
    for directory in {original, resolved}:
        for ancestor in (directory, *directory.parents):
            try:
                if (ancestor / ".no-memory").exists():
                    return "no-memory"
            except OSError:
                unreadable = True
    return "unreadable" if unreadable else ""


def has_no_memory_marker(cwd):
    return no_memory_status(cwd) == "no-memory"


def path_id(raw_path):
    """A stable locator for a transcript; the stored path is scrubbed and may collide."""
    digest = sha256(raw_path.encode()).hexdigest()
    return digest[:12] + "." + digest[12:24]


def guessed_key(session):
    """The session key a transcript most likely carries, from its filename."""
    stem = session.path.stem
    if session.source == "codex":
        match = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", stem)
        return "codex:" + match[0] if match else ""
    return session.source + ":" + (session.id or stem)


def collect(config, sources, pending, aliases, since, now, dispatch_roots, model_sessions=(), bots=None):
    t3_path, t3_configured = t3_userdata_path(config)
    bots = bots if bots is not None else BotSessions(t3_path, t3_configured)
    delegated = dispatch_ids(dispatch_roots)
    exclusion = config.get("exclude_cwd_globs", ["/tmp", os.environ.get("TMPDIR", "")])
    exclusion = [os.path.normpath(os.path.expanduser(os.path.expandvars(glob))) for glob in exclusion if glob]
    counts = Counter()
    by_id = {s["path_id"]: s for s in sources.values() if s.get("path_id")}
    # Older rows only carry the scrubbed path; trust it only when it is unique and intact.
    legacy_paths = Counter(s["path"] for s in sources.values() if not s.get("path_id"))
    by_path = {s["path"]: s for s in sources.values()
               if not s.get("path_id") and legacy_paths[s["path"]] == 1 and "[REDACTED]" not in s["path"]}
    by_key = {key: s for key, s in sources.items() if not s.get("path_id")}
    retry_ids = {p["path_id"]: p for p in pending.values() if p.get("path_id")}
    retry_paths = {p["path"]: p for p in pending.values() if not p.get("path_id") and "[REDACTED]" not in p["path"]}
    candidates = []
    next_pending = dict(pending)
    discovered_paths = set()
    for session in discover(config, t3_path):
        try:
            stat = session.path.stat()
        except OSError:
            continue
        raw_path = str(session.path)
        stored_path = scrub(raw_path)
        locator = path_id(raw_path)
        discovered_paths.update((stored_path, locator))
        previous = (by_id.get(locator) or by_path.get(stored_path) or by_key.get(guessed_key(session)) or {})
        retrying = retry_ids.get(locator) or retry_paths.get(stored_path)
        if not previous and not retrying and stat.st_mtime < since:
            continue
        changed = (stat.st_mtime_ns, stat.st_size, [stat.st_dev, stat.st_ino]) != (
            previous.get("mtime_ns"), previous.get("size"), previous.get("inode"))
        if not changed and previous.get("path_id", locator) == locator and not retrying:
            continue
        counts["discovered"] += 1
        counts[session.source] += 1
        try:
            sid, reason, state, turns, incomplete = read_session(
                session, previous, tuple(config.get("t3_bot_prefixes", ())))
        except OSError:
            sid, reason, state, turns, incomplete = session.id or session.path.stem, "unreadable", {}, [], True
        key = session.source + ":" + scrub(sid)
        retry = pending.get(key) or retrying or {}
        if retry and retry["key"] != key:
            next_pending.pop(retry["key"], None)
        cutoff = previous.get("since", retry.get("since", None if previous else since))
        turns = [turn for turn in turns if cutoff is None or turn["time"] is None or turn["time"] >= cutoff]
        first_pending = retry.get("first", min(
            (turn["time"] for turn in turns if turn["time"] is not None), default=stat.st_mtime))
        if (session.source, sid) in delegated:
            reason = "dispatch"
        if session.source == "codex" and sid in model_sessions:
            reason = "memory"
        reason = reason or bots.classify(session.source, sid, state.get("cwd", session.cwd))
        if not reason and excluded_cwd(state.get("cwd", session.cwd), BOT_WORKSPACES):
            reason = "bot-workspace"
        if not reason and excluded_cwd(state.get("cwd", session.cwd), exclusion):
            reason = "excluded-cwd"
        if not reason:
            reason = no_memory_status(state.get("cwd", session.cwd))
        if not reason and stat.st_mtime > now - config.get("quiet_seconds", 3600):
            reason = "active"
        if reason:
            counts[reason] += 1
            if reason in ("active", "agy-unknown", "t3-pending", "unreadable"):
                next_pending[key] = {"key": key, "path": stored_path, "path_id": locator,
                                     "first": first_pending, "reason": reason, "since": cutoff}
            else:
                next_pending.pop(key, None)
                # A sidechain or helper transcript can share its parent's id; only drop a
                # progress record that belongs to this very file.
                if sources.get(key, {}).get("path_id", locator) == locator and previous is sources.get(key):
                    sources.pop(key, None)
            continue
        topic, repo = topic_for(state["cwd"], aliases, config)
        state["topic"] = topic
        state["path_id"] = locator
        state["since"] = cutoff
        counts["corrupt_records"] += state.pop("corrupt_records")
        if turns:
            counts["eligible"] += 1
            counts["complete_turns"] += len(turns)
        else:
            counts["incomplete" if incomplete else "no_new_turns"] += 1
        context = previous.get("context") if state.pop("continued") else None
        if context and cutoff is not None and context.get("time") is not None and context["time"] < cutoff:
            context = None
        checkpoint = {"offset": state.pop("start_offset"), "fingerprint": state.pop("start_fingerprint"),
                      "context": context}
        candidates.append({"key": key, "state": clean(state), "context": context,
                           "checkpoint": checkpoint,
                           "turns": turns, "topic": topic, "repo": repo, "incomplete": incomplete,
                           "first": first_pending, "was_pending": bool(retry)})
    for row in next_pending.values():
        if row.get("path_id", row["path"]) not in discovered_paths:
            # Retain a pointer for a disappeared transcript. It may be restored.
            counts["missing_pending"] += 1
    return counts, candidates, next_pending
