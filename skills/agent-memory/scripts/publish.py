"""Validate model operations and publish a recoverable private Git batch."""
from contextlib import contextmanager
from datetime import date
import difflib
import errno
import fcntl
from hashlib import sha256
from itertools import chain
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
from uuid import uuid4

from common import MemoryError, atomic_write, dump, git_env, inspect_git, jsonl, private_path, sync_dir
from filter import clean, scrub


TYPES = {"user", "feedback", "project", "reference"}
KEY = r"[a-z0-9][a-z0-9-]{0,79}"
ENTRY = re.compile(rf"(?:global|projects/(?P<project>{KEY}))/{KEY}\.md")
INDEX = re.compile(rf"(?:projects/{KEY}/)?MEMORY\.md")
BATCH_PATTERN = r"[0-9]{8}T[0-9]{6}\.[0-9a-f]{8}\.[0-9a-f]{8}"
NOTE = re.compile(BATCH_PATTERN + r"\.md")
BATCH = re.compile(BATCH_PATTERN)
REVIEW_STATE = ".state/review-state.json"
REVIEW_VERDICTS = {"ok", "needs-verify", "suggest-update", "suggest-archive", "suggest-supersede"}
OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
REVIEW_HASH = re.compile(r"[0-9a-f]{64}")
# Keep every source an updated entry merges, so reverting a batch can withdraw all of them.
MAX_SOURCES = 20
ENTRY_BODY_BYTES = 8192
PENDING_CANDIDATES = ".state/pending-candidates.jsonl"
CANDIDATE_ID = re.compile(r"cand:[0-9a-f]{16}")
CANDIDATE_FIELDS = {"candidate_id", "type", "scope", "claim", "why", "how", "evidence", "topic", "said_at"}
CANDIDATE_REQUIRED = {"candidate_id", "type", "scope", "claim", "evidence", "topic"}
MAX_CANDIDATE_RETRIES = 3
FIELDS = {"name", "description", "type", "sources", "confirmed"}
WHY = "\n\n**Why:** "
HOW = "\n\n**How to apply:** "
LEGACY_SOURCES = ".state/sources.jsonl"
SOURCE_SHARD = re.compile(r"\.state/sources/[0-9a-f]-[0-9]{8}\.jsonl")
SOURCE_SHARD_BYTES = 4 * 1024 * 1024
SEEN_PER_RECORD = 2048


def parse_entry(value):
    front, separator, body = value.removeprefix("---\n").partition("\n---\n")
    if not value.startswith("---\n") or not separator:
        raise MemoryError("条目缺少 frontmatter")
    try:
        fields = {}
        for line in front.splitlines():
            key, serialized = line.split(": ", 1)
            if key in fields:
                raise ValueError
            fields[key] = json.loads(serialized)
    except (ValueError, TypeError):
        raise MemoryError("条目 frontmatter 格式错误") from None
    return fields, body.strip()


def render_entry(fields, body):
    return "---\n" + "".join(f"{key}: {dump(value)}\n" for key, value in fields.items()) + "---\n\n" + body.strip() + "\n"


def split_body(body):
    statement, _, how = body.partition(HOW)
    claim, _, why = statement.partition(WHY)
    return claim, why, how


def digest(text):
    return sha256(text.encode()).hexdigest()


def entry_items(files):
    return {name: parse_entry(value) for name, value in files.items() if ENTRY.fullmatch(name)}


def entry_project(name):
    return ENTRY.fullmatch(name)["project"]


def single(value, limit):
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= limit
            and not any(ord(c) < 32 for c in value))


def markdown(text):
    return text.replace("\\", "\\\\").replace("[", r"\[").replace("]", r"\]").replace("<", "&lt;")


def rebuild_indexes(files, directions):
    for name in list(files):
        if INDEX.fullmatch(name):
            del files[name]
    topics = {}
    top = ["# Global memory", ""]
    for name, (fields, _) in sorted(entry_items(files).items()):
        label = markdown(fields["name"])
        trigger = markdown(fields["description"])
        key = entry_project(name)
        if key:
            topics.setdefault(key, []).append(f"- [{label}]({PurePosixPath(name).name}) — {trigger}")
        else:
            top.append(f"- [{label}]({name}) — {trigger}")
    for key, lines in sorted(topics.items()):
        direction = directions.get(key)
        if direction is None:
            direction = f"{key} 相关决定与事实"
        if not single(direction, 240):
            raise MemoryError("topic 方向无效")
        direction = markdown(direction)
        index = f"projects/{key}/MEMORY.md"
        top.append(f"- [{key}]({index}) — {direction}")
        files[index] = "\n".join([f"# {key}", "", direction, "", *lines]) + "\n"
    files["MEMORY.md"] = "\n".join(top) + "\n"


def validate_entry(name, fields, body):
    if set(fields) != FIELDS or not single(fields["name"], 100) or not single(fields["description"], 240):
        raise MemoryError("条目名称、触发条件或字段无效")
    if not isinstance(fields["type"], str) or fields["type"] not in TYPES or not ENTRY.fullmatch(name):
        raise MemoryError("条目类型或路径无效")
    sources = fields["sources"]
    if (not isinstance(sources, list) or not 1 <= len(sources) <= MAX_SOURCES
            or not all(single(s, 256) for s in sources)):
        raise MemoryError("条目来源无效")
    try:
        if date.fromisoformat(fields["confirmed"]).isoformat() != fields["confirmed"]:
            raise ValueError
    except (TypeError, ValueError):
        raise MemoryError("条目日期无效") from None
    claim, why, _ = split_body(body)
    if not claim.strip():
        raise MemoryError("条目需要命题")
    if fields["type"] in ("feedback", "project") and not why.strip():
        raise MemoryError("条目需要理由")
    if len(body.splitlines()) > 80 or len(body.encode()) > ENTRY_BODY_BYTES:
        raise MemoryError("条目超过行数或大小上限")


SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def slug(label):
    value = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:50].rstrip("-")
    if value:
        return value
    return "entry-" + sha256(label.encode()).hexdigest()[:12]


def migrate_aliases(files, aliases):
    directions = json.loads(files.get(".state/directions.json", "{}"))
    moves = {}
    for old, new in aliases.items():
        visited = {old}
        while new in aliases and new not in visited:
            visited.add(new)
            new = aliases[new]
        if new in visited:
            raise MemoryError("topic 别名形成循环")
        for name in sorted(files):
            if ENTRY.fullmatch(name) and entry_project(name) == old:
                renamed = f"projects/{new}/" + Path(name).name
                if renamed in files:
                    if files[renamed] == files[name]:
                        del files[name]
                        moves[name] = renamed
                        continue
                    stem = Path(name).stem[:48]
                    renamed = f"projects/{new}/{stem}-{slug(old)[:16]}.md"
                    if renamed in files:
                        raise MemoryError("topic 别名归并遇到条目路径冲突")
                files[renamed] = files.pop(name)
                moves[name] = renamed
        if old in directions and old != new:
            directions.setdefault(new, directions.pop(old))

    files[".state/directions.json"] = dump(directions) + "\n"
    rebuild_indexes(files, directions)
    if moves and REVIEW_STATE in files:
        state = review_entries(json.loads(files[REVIEW_STATE]))
        for old, new in moves.items():
            if old not in state:
                continue
            prior = state.pop(old)
            current = state.get(new, {})
            if (prior.get("last_reviewed") or "") > (current.get("last_reviewed") or ""):
                prior, current = current, prior
            merged = {**prior, **current, "aliases": normalize_review_aliases(
                [*current.get("aliases", []), *prior.get("aliases", [])])}
            # Keep the hash with the status it was recorded for, including legacy status without a hash.
            if "status" in current and "old_hash" not in current:
                merged.pop("old_hash", None)
            state[new] = merged
        files[REVIEW_STATE] = dump(state) + "\n"
    return moves


def scope_project(scope, known_topics):
    if scope == "global":
        return None
    if isinstance(scope, str) and scope.startswith("topic:"):
        key = scope.removeprefix("topic:")
        if re.fullmatch(KEY, key) and key in known_topics:
            return key
    raise MemoryError("scope 必须为 global 或已知项目")


def apply_operations(files, operations, evidence, tombstones, aliases, today, batch, *,
                     known_topics=(), note_operations=None, accepted=None, times=None, repo_heads=None):
    if aliases:
        migrate_aliases(files, aliases)
    directions = json.loads(files.get(".state/directions.json", "{}"))
    counts = {name: 0 for name in ("add", "update", "supersede", "archive", "skip", "conflict", "to-retro")}
    details, history = [], []
    blocked = {row["source_key"] for row in tombstones}

    acknowledged = note_operations or {}
    repo_heads = repo_heads or {}
    for index, operation in enumerate(operations):
        trial = dict(files)
        trial_directions = dict(directions)
        delta = dict.fromkeys(counts, 0)
        new_details, new_history = [], []
        allowed = evidence | {key for key, target in acknowledged.items() if target == index}
        try:
            apply_operation(trial, trial_directions, operation, allowed, blocked, today, batch,
                            delta, new_details, new_history, times or {}, known_topics, repo_heads)
            if trial != files or trial_directions != directions:
                rebuild_indexes(trial, trial_directions)
                validate_index_limits(trial)
        except (MemoryError, UnicodeError) as error:
            counts["skip"] += 1
            message = str(error) if isinstance(error, MemoryError) else "模型操作包含无效的 Unicode 字符"
            details.append(("skip", message))
            history.append({"op": "skip", "reason": message, "skip_reason": "invalid-operation"})
            continue
        files.update(trial)
        for name in files.keys() - trial.keys():
            del files[name]
        directions = trial_directions
        if accepted is not None:
            accepted.add(index)
        for kind, count in delta.items():
            counts[kind] += count
        details.extend(new_details)
        history.extend(new_history)

    files[".state/directions.json"] = dump(directions) + "\n"
    rebuild_indexes(files, directions)
    return counts, details, history


def apply_operation(files, directions, operation, evidence, blocked, today, batch, counts, details, history,
                    times, known_topics, repo_heads):
    # A slug is restricted to short kebab-case below, and English filenames such as
    # "delegate-reply-sends-confirmed-text" trip the long-token entropy check, so it is checked separately.
    unchecked = {key: value for key, value in operation.items() if key != "slug"} if isinstance(operation, dict) else None
    if unchecked is None or clean(unchecked) != unchecked:
        raise MemoryError("模型操作包含凭证或结构无效")
    try:
        dump(operation).encode()
    except (UnicodeError, ValueError):
        raise MemoryError("模型操作包含无效的 JSON 值") from None
    kind = operation.get("op")
    if not isinstance(kind, str) or kind not in counts:
        raise MemoryError("模型返回未知操作")
    reason = operation.get("reason", "")
    if kind in ("conflict", "skip", "to-retro"):
        if not single(reason, 600):
            raise MemoryError("模型操作缺少原因")
        counts[kind] += 1
        details.append((kind, reason))
        history.append({"op": kind, "reason": reason})
        return
    sources = operation.get("sources")
    target = operation.get("target")
    if isinstance(sources, list) and kind != "add" and isinstance(target, str) and target in files:
        # Models often repeat the target's existing sources on an update; keep only this batch's.
        known = set(parse_entry(files[target])[0]["sources"])
        sources = [s for s in sources if s not in known] or sources
    if (not isinstance(sources, list) or not 1 <= len(sources) <= 5
            or not all(isinstance(s, str) and s in evidence for s in sources)):
        raise MemoryError("模型引用了本批以外的来源")
    sources = list(dict.fromkeys(sources))
    if blocked.intersection(sources):
        counts["skip"] += 1
        history.append({"op": "skip", "reason": "withdrawn source", "skip_reason": "withdrawn-source"})
        return
    old = operation.get("target")
    old_project = None
    if kind != "add":
        if not isinstance(old, str) or not ENTRY.fullmatch(old):
            raise MemoryError("操作目标路径无效")
        old_project = entry_project(old)
        if old_project and old_project not in known_topics:
            raise MemoryError("目标路径引用了未知项目 scope")
    project = old_project
    if kind != "archive" or "scope" in operation:
        project = scope_project(operation.get("scope"), known_topics)
    if kind in ("update", "archive") and project != old_project:
        raise MemoryError("操作目标路径与 scope 不一致")
    if kind != "add":
        if old not in files:
            counts["skip"] += 1
            history.append({"op": "skip", "reason": "target already absent", "path": old, "skip_reason": "missing-target"})
            return
    if kind == "archive":
        del files[old]
        reset_entry_review(files, old)
        counts[kind] += 1
        history.append({"op": kind, "path": old, "sources": sources})
        return
    category = operation.get("type")
    if not isinstance(category, str) or category not in TYPES:
        raise MemoryError("模型输出的条目类型无效")
    name, trigger, claim = (operation.get(k) for k in ("name", "description", "claim"))
    if not single(name, 100) or not single(trigger, 240) or not isinstance(claim, str):
        raise MemoryError("模型输出的条目内容无效")
    for key in ("why", "how"):
        if key in operation and (not isinstance(operation[key], str) or not operation[key].strip()):
            raise MemoryError("模型输出的理由或应用方式无效")
    why, how = (operation.get(key, "").strip() for key in ("why", "how"))
    if category == "feedback" and not how:
        raise MemoryError("feedback 条目需要应用方式")
    direction = operation.get("direction")
    if direction is not None and (not project or not single(direction, 240)):
        raise MemoryError("项目方向需要有效的项目 scope 和单行内容")
    directory = f"projects/{project}" if project else "global"
    proposed = operation.get("slug")
    stem = proposed if isinstance(proposed, str) and len(proposed) <= 50 and SLUG.fullmatch(proposed) else slug(name)
    target = old if kind == "update" else f"{directory}/{stem}.md"
    # The date the user last said it, not the publish date, so replays and backfills order correctly.
    said = [times[s][:10] for s in sources if times.get(s)]
    fields = dict(name=name, description=trigger, type=category, sources=sources,
                  confirmed=max(said) if said else today)
    prior = parse_entry(files[old])[0] if kind == "update" else None
    if prior:
        fields["sources"] = list(dict.fromkeys(sources + prior["sources"]))[:MAX_SOURCES]
        fields["confirmed"] = max(fields["confirmed"], prior["confirmed"])
    body = claim.strip() + (WHY + why if why else "") + (HOW + how if how else "")
    if split_body(body) != (claim.strip(), why, how):
        raise MemoryError("模型输出的正文包含段落分隔符")
    validate_entry(target, fields, body)
    if target in files and kind != "update":
        other, other_body = parse_entry(files[target])
        if (other["name"], other_body) == (name, body) and kind != "supersede":
            counts["skip"] += 1
            history.append({"op": "skip", "reason": "already exists", "skip_reason": "duplicate"})
            return
        if target == old and kind == "supersede":
            target = f"{directory}/{stem}-{batch[-8:]}.md"
        else:
            # Different entries can share a filename (e.g. two Chinese titles that both reduce to "bot").
            # The path is only a locator, so give the newcomer a stable suffix instead of dropping it.
            digest = sha256((name + "\0" + body).encode()).hexdigest()
            for size in (6, 12, 24):
                target = f"{directory}/{stem}-{digest[:size]}.md"
                if target not in files:
                    break
            validate_entry(target, fields, body)
    if kind == "supersede":
        del files[old]
    if scrub(target) != target or scrub(body) != body:
        raise MemoryError("新条目路径或正文复扫发现凭证")
    files[target] = render_entry(fields, body)
    if kind in ("update", "supersede") or project in repo_heads:
        reset_entry_review(files, old, target, repo_head=repo_heads.get(project))
    if direction is not None:
        directions[project] = direction
    counts[kind] += 1
    history.append({"op": kind, "path": target, "previous": old, "sources": sources})


def validate_index_limits(files):
    for name, value in files.items():
        if INDEX.fullmatch(name):
            if len(value.splitlines()) > 250 or len(value.encode()) > 32768:
                raise MemoryError("索引超过行数或大小上限")
            if scrub(value) != value:
                raise MemoryError("索引复扫发现凭证")


def validate_candidate_body(candidate, original=""):
    claim, why, how = (candidate.get(key, "") for key in ("claim", "why", "how"))
    if not all(isinstance(value, str) for value in (claim, why, how)) or not claim.strip():
        raise MemoryError("候选正文无效")
    body = claim + (WHY + why if why else "") + (HOW + how if how else "")
    try:
        size = len(body.encode())
    except UnicodeError:
        raise MemoryError("候选正文包含无效的 Unicode 字符") from None
    if size > ENTRY_BODY_BYTES:
        raise MemoryError("候选正文超过大小上限")
    if len(original) >= 400 and any(
            len(value) >= 400 and (
                original in value or value in original
                or difflib.SequenceMatcher(None, original, value, autojunk=False).find_longest_match(
                    0, len(original), 0, len(value)
                ).size >= 400
            ) for value in (claim, why, how)):
        raise MemoryError("候选正文照抄长段用户消息")


def validate_pending_candidate(row, original=""):
    if not isinstance(row, dict) or set(row) != {"candidate", "retries"}:
        raise MemoryError("待重试候选结构无效")
    retries = row["retries"]
    if type(retries) is not int or not 0 <= retries < MAX_CANDIDATE_RETRIES:
        raise MemoryError("待重试候选重试次数无效")
    candidate = row["candidate"]
    if (not isinstance(candidate, dict) or not CANDIDATE_REQUIRED <= set(candidate)
            or set(candidate) - CANDIDATE_FIELDS):
        raise MemoryError("待重试候选字段无效")
    cid = candidate["candidate_id"]
    if not isinstance(cid, str) or not CANDIDATE_ID.fullmatch(cid):
        raise MemoryError("待重试候选 ID 无效")
    kind = candidate["type"]
    if not isinstance(kind, str) or kind not in TYPES:
        raise MemoryError("待重试候选类型无效")
    scope = candidate["scope"]
    if not isinstance(scope, str) or (
            scope != "global" and not (scope.startswith("topic:") and re.fullmatch(KEY, scope.removeprefix("topic:")))):
        raise MemoryError("待重试候选范围无效")
    topic = candidate["topic"]
    if not isinstance(topic, str) or (topic and not re.fullmatch(KEY, topic)):
        raise MemoryError("待重试候选项目无效")
    said = candidate.get("said_at")
    if said is not None and not single(said, 64):
        raise MemoryError("待重试候选时间无效")
    for field in ("why", "how"):
        if field in candidate and (not isinstance(candidate[field], str) or not candidate[field].strip()):
            raise MemoryError("待重试候选理由或应用方式无效")
    if kind in ("feedback", "project") and "why" not in candidate:
        raise MemoryError("待重试候选缺少理由")
    evidence = candidate["evidence"]
    if (not isinstance(evidence, dict) or evidence.keys() != {"key"}
            or not single(evidence["key"], 256)):
        raise MemoryError("待重试候选来源只能保存证据键")
    validate_candidate_body(candidate, original)


def review_entries(data):
    if isinstance(data, dict):
        data = data.get("entries", data)
    if not isinstance(data, dict):
        raise MemoryError("记忆复核条目必须为 JSON 对象")
    return data


def normalize_review_aliases(aliases):
    labels = {}
    for alias in aliases:
        label = " ".join(alias.split())
        labels.setdefault(label.casefold(), label)
    return list(labels.values())[:32]


def report_target(row, files, aliases):
    original = row["target"]
    target = original
    moves = aliases.get("entry_moves", {})
    visited = set()
    while target not in files and target in moves and target not in visited:
        visited.add(target)
        target = moves[target]
    if target in files:
        return target
    topic = aliases.get("topics", {}).get(entry_project(original))
    if topic:
        renamed = f"projects/{topic}/{Path(original).name}"
        if renamed in files:
            return renamed
    return original


def initial_state(store, files, aliases=None):
    if REVIEW_STATE in files:
        return review_entries(json.loads(files[REVIEW_STATE]))
    filename = store.safe(REVIEW_STATE)
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return {}
    except OSError:
        raise MemoryError("旧复核状态无法读取") from None
    try:
        with os.fdopen(fd, encoding="utf-8") as handle:
            limit = 16 * 1024 * 1024
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise MemoryError("旧复核状态必须为普通文件")
            raw = handle.read(limit + 1)
        if len(raw.encode()) > limit:
            raise MemoryError("旧复核状态过大")
        state = review_entries(json.loads(raw))
    except (OSError, ValueError, UnicodeError):
        raise MemoryError("旧复核状态格式无效") from None
    for row in state.values():
        if isinstance(row, dict):
            row.setdefault("status", "ok")
    validate_review_state(state)
    if clean(state) != state:
        raise MemoryError("旧复核状态复扫发现凭证")
    migrated = {}
    for target, row in state.items():
        moved = report_target({"target": target}, files, aliases or {}) if aliases else target
        migrated[moved] = {**row, "aliases": normalize_review_aliases(row.get("aliases", []))}
    return migrated


def repo_head(repo):
    head = inspect_git(repo, "rev-parse", "--verify", "HEAD") if repo else ""
    return head if OID.fullmatch(head) else None


def reset_entry_review(files, target, replacement=None, *, repo_head=None):
    state = review_entries(json.loads(files.get(REVIEW_STATE, "{}")))
    prior = state.pop(target, None)
    if prior is None and not repo_head:
        return
    if replacement is not None:
        prior = prior or {}
        aliases = prior.get("aliases")
        baseline = repo_head or prior.get("repo_head")
        if aliases or baseline:
            row = {"status": "ok", "old_hash": digest(files[replacement])}
            if aliases:
                row["aliases"] = aliases
            if baseline:
                row["repo_head"] = baseline
            state[replacement] = row
    files[REVIEW_STATE] = dump(state) + "\n"


def validate_review_state(data):
    allowed = {"last_reviewed", "repo_head", "status", "note", "suggestion", "aliases", "old_hash"}
    for target, row in review_entries(data).items():
        if not ENTRY.fullmatch(target) or not isinstance(row, dict) or row.keys() - allowed:
            raise MemoryError("复核状态条目无效")
        if "last_reviewed" in row:
            try:
                if date.fromisoformat(row["last_reviewed"]).isoformat() != row["last_reviewed"]:
                    raise ValueError
            except (TypeError, ValueError):
                raise MemoryError("复核日期无效") from None
        if row.get("repo_head") is not None and (not isinstance(row["repo_head"], str)
                                                or not OID.fullmatch(row["repo_head"])):
            raise MemoryError("复核仓库版本无效")
        if row.get("status") not in ("ok", "needs-verify"):
            raise MemoryError("复核状态无效")
        if "old_hash" in row and (not isinstance(row["old_hash"], str) or not REVIEW_HASH.fullmatch(row["old_hash"])):
            raise MemoryError("复核条目版本无效")
        if "note" in row and not single(row["note"], 1000):
            raise MemoryError("复核备注无效")
        if "suggestion" in row and row["suggestion"] not in ("suggest-update", "suggest-archive", "suggest-supersede"):
            raise MemoryError("复核建议无效")
        aliases = row.get("aliases", [])
        if (not isinstance(aliases, list) or len(aliases) > 32
                or not all(single(alias, 160) for alias in aliases)):
            raise MemoryError("复核别名无效")


def validate_files(files):
    validate_index_limits(files)
    for name, value in files.items():
        if not managed(name) or scrub(name) != name:
            raise MemoryError("发布路径无效")
        if len(value.encode()) > 16 * 1024 * 1024:
            raise MemoryError("发布文件过大")
        # JSON stores escaped line breaks, so inspect the decoded scalar values.
        if name.endswith(".jsonl"):
            data = parse_jsonl(value)
            if name == PENDING_CANDIDATES:
                for row in data:
                    validate_pending_candidate(row)
        elif name.endswith(".json"):
            data = json.loads(value)
            if name == REVIEW_STATE:
                validate_review_state(data)
            if name.startswith(".state/batches/"):
                notes = data.get("notes") if isinstance(data, dict) else None
                if not isinstance(notes, list) or not all(isinstance(note, str) and NOTE.fullmatch(note) for note in notes):
                    raise MemoryError("批次包含无效 note ID")
                if data.get("kind") == "review":
                    reports = data.get("reports")
                    if not isinstance(reports, list) or not all(
                            isinstance(report, str) and BATCH.fullmatch(report) for report in reports):
                        raise MemoryError("批次包含无效 report ID")
        elif ENTRY.fullmatch(name):
            fields, body = parse_entry(value)
            data = [fields, body]
            validate_entry(name, fields, body)
        else:
            data = value
        if clean(data) != data:
            raise MemoryError("发布复扫发现凭证")
    projection = dict(files)
    directions = json.loads(files.get(".state/directions.json", "{}"))

    rebuild_indexes(projection, directions)
    if any(files.get(key) != projection.get(key) for key in files.keys() | projection.keys() if INDEX.fullmatch(key)):
        raise MemoryError("两级索引与条目不一致")


def managed(name):
    return (name == REVIEW_STATE or bool(INDEX.fullmatch(name)) or bool(ENTRY.fullmatch(name)) or bool(SOURCE_SHARD.fullmatch(name)) or bool(re.fullmatch(
        r"(?:log|retro-candidates)/[0-9]{4}-[0-9]{2}-[0-9]{2}\.md|"
        r"\.state/(?:sources|pending|pending-candidates|runs|tombstones)\.jsonl|\.state/(?:aliases|directions|note-cursor)\.json",
        name)) or (name.startswith(".state/batches/") and name.endswith(".json")
                   and bool(BATCH.fullmatch(name.removeprefix(".state/batches/")[:-5]))))


class Store:
    def __init__(self, home):
        self.home = home
        self.root = private_path(home, home / "memory")
        self.git_dir = self.root / ".git"
        self.lock_fd = None

    def safe(self, name):
        value = self.root / name
        if self.root not in value.resolve().parents or value.resolve() != value:
            raise MemoryError("记忆目录内存在越界路径或软链")
        return value

    @contextmanager
    def locked(self):
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = private_path(self.home, self.home / ".memory.lock")
        fd = os.open(lock, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            for folder in self.home.glob(".memory-stage-*"):
                if folder.is_dir() and not folder.is_symlink():
                    shutil.rmtree(folder)
            for name in ("HEAD.lock", "index.lock", "refs/heads/memory.lock"):
                self.safe(".git/" + name).unlink(missing_ok=True)
            self.clean_projection_temps()
            self.lock_fd = handle.fileno()
            try:
                yield
            finally:
                self.lock_fd = None

    def clean_projection_temps(self):
        # Notes are written independently and may have a live temp in inbox.
        roots = [".state", "global", "projects", "log", "retro-candidates"]
        for directory in [self.root, *(self.safe(name) for name in roots)]:
            for parent, subdirs, names in os.walk(directory, followlinks=False):
                if Path(parent) == self.root:
                    subdirs.clear()
                for filename in names:
                    if filename.startswith(".write-"):
                        candidate = Path(parent) / filename
                        if not candidate.is_symlink():
                            candidate.unlink(missing_ok=True)

    def git(self, *args, data=None, index=None, optional=False, repository=None, environment=None):
        repository = self.root if repository is None else repository
        if repository == self.root:
            self.safe(".git")
        env = git_env()
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        env.update(environment or {})
        result = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.fsync=committed",
             "-c", "user.name=rstack-memory", "-c", "user.email=memory@example.com",
             "-c", "commit.gpgSign=false", "-C", str(repository), "--git-dir=.git", "--work-tree=.", *args],
            text=True, encoding="utf-8", input=data, stdin=subprocess.DEVNULL if data is None else None,
            capture_output=True, env=env, timeout=60,
            pass_fds=(self.lock_fd,) if self.lock_fd is not None else (),
        )
        if result.returncode:
            if optional:
                return ""
            raise MemoryError("私有记忆 Git 操作失败：" + args[0])
        return result.stdout

    def head(self):
        if not self.safe(".git").exists():
            return ""
        return self.git("rev-parse", "--verify", "HEAD", optional=True).strip()

    def snapshot(self, revision=None):
        revision = self.head() if revision is None else revision
        return self.snapshot_selected(revision, lambda _: True)

    def snapshot_selected(self, revision, predicate):
        if not revision:
            return {}
        result = {}
        entries = self.git("ls-tree", "-r", "-z", revision).split("\0")
        objects = []
        for row in filter(None, entries):
            metadata, name = row.split("\t", 1)
            mode, kind, oid = metadata.split(" ")
            if not managed(name):
                raise MemoryError("私有 Git 提交包含未知文件")
            if mode != "100644" or kind != "blob":
                raise MemoryError("私有 Git 提交包含不支持的文件类型")
            if predicate(name):
                objects.append((name, oid))
        if not objects:
            return result
        env = git_env()
        data = subprocess.run(
            ["git", "-C", str(self.root), "--git-dir=.git", "cat-file", "--batch"],
            input="".join(oid + "\n" for _, oid in objects).encode(),
            check=True, capture_output=True, env=env, timeout=60,
        ).stdout
        position = 0
        for name, oid in objects:
            end = data.index(b"\n", position)
            received, kind, raw_size = data[position:end].split()
            size = int(raw_size)
            if received.decode() != oid or kind != b"blob" or size > 16 * 1024 * 1024:
                raise MemoryError("私有 Git 对象无效")
            position = end + 1
            result[name] = data[position:position + size].decode()
            position += size + 1
        return result

    def notes(self):
        folder = self.safe("inbox")
        for file in sorted(folder.glob("*.md")):
            if NOTE.fullmatch(file.name):
                try:
                    raw = self.safe("inbox/" + file.name).read_text(encoding="utf-8")
                except FileNotFoundError:
                    continue
                yield file.name, scrub(raw)

    def checkpoint(self, stage):
        """Fault injection seam for tests."""

    def recover(self):
        head = self.head()
        if not head:
            return
        applied_file = self.safe(".state/applied")
        applied = applied_file.read_text().strip() if applied_file.exists() else ""
        if applied == head:
            return
        if applied and (not re.fullmatch(r"[a-f0-9]{40,64}", applied)
                        or applied not in self.git("rev-list", head, "--").splitlines()):
            raise MemoryError("已应用的记忆提交与 HEAD 不在同一历史")
        trailer = re.findall(r"^Memory-Batch: (\S+)$", self.git("show", "-s", "--format=%B", head), re.M)
        if len(trailer) != 1 or not BATCH.fullmatch(trailer[0]):
            raise MemoryError("记忆提交缺少 batch trailer")
        snapshot = self.snapshot(head)
        batch_path = ".state/batches/" + trailer[0] + ".json"
        if batch_path not in snapshot:
            raise MemoryError("记忆提交缺少 batch 对账清单")
        previous = self.snapshot(applied)
        stale = previous.keys() - snapshot.keys()
        if not applied:
            # The marker can be lost independently of the Git history.
            history = self.git("log", "--format=", "--name-only", "-z", head).split("\0")
            stale |= {name for name in history if managed(name)} - snapshot.keys()
        validate_files(snapshot)
        self.checkpoint("materialize")
        for name in sorted(stale):
            target = self.safe(name)
            if target.exists():
                target.unlink()
                sync_dir(target.parent)
            # Remove a project folder after its last projected file is deleted.
            folder = target.parent
            if name.startswith("projects/") and folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
                sync_dir(folder.parent)
        for name in sorted(snapshot):
            if previous.get(name) == snapshot[name]:
                continue
            target = self.safe(name)
            if name.startswith(".state/batches/"):
                self.checkpoint("write-batch")
            if name == LEGACY_SOURCES or SOURCE_SHARD.fullmatch(name):
                self.checkpoint("advance-watermarks")
            atomic_write(target, snapshot[name])
        # A normal invocation recovers before making another batch. Walking
        # all outstanding manifests also handles a missing applied marker.
        for name in sorted(snapshot):
            if not name.startswith(".state/batches/") or name in previous:
                continue
            batch = json.loads(snapshot[name])
            for note in batch["notes"]:
                if not NOTE.fullmatch(note):
                    raise MemoryError("批次包含无效 note ID")
                self.checkpoint("consume-note")
                note_path = self.safe("inbox/" + note)
                if note_path.exists():
                    note_path.unlink()
                    sync_dir(note_path.parent)
            if batch.get("kind") == "review":
                for report in batch["reports"]:
                    self.checkpoint("consume-report")
                    report_path = self.safe(f"inbox/reports/{report}.json")
                    if report_path.exists():
                        report_path.unlink()
                        sync_dir(report_path.parent)
        self.git("read-tree", head)
        atomic_write(applied_file, head + "\n")

    def commit(self, files, batch, expected, authored=None):
        validate_files(files)
        for name in files:
            self.safe(name)
        if self.head() != expected:
            raise MemoryError("记忆 Git HEAD 已变化")
        with tempfile.TemporaryDirectory(prefix=".memory-stage-", dir=self.home) as stage:
            stage = Path(stage)
            first = not self.git_dir.exists()
            repository = stage / "repository" if first else self.root
            if first:
                repository.mkdir(mode=0o700)
                self.git("init", "--quiet", "--template=", "--initial-branch=memory", repository=repository)
                (repository / ".git" / "info").mkdir(exist_ok=True)
                atomic_write(repository / ".git" / "info" / "exclude", "/inbox/\n/.state/applied\n")
            index = stage / "index"
            self.git("read-tree", expected or "--empty", index=index, repository=repository)
            before = self.snapshot(expected) if expected else {}
            manifest_path = f".state/batches/{batch}.json"
            manifest = json.loads(files.get(manifest_path, "{}"))
            if manifest.get("kind") == "review":
                allowed = {manifest_path, REVIEW_STATE, f"log/{manifest['time'][:10]}.md"}
                if any(before.get(name) != files.get(name) for name in before.keys() | files.keys()
                       if name not in allowed):
                    raise MemoryError("复核批次尝试修改范围外的文件")
            entries = []
            for name, value in sorted(files.items()):
                if before.get(name) == value:
                    continue
                oid = self.git("hash-object", "-w", "--stdin", data=value, repository=repository).strip()
                entries.append(f"100644 {oid}\t{name}\0")
            for name in sorted(before.keys() - files.keys()):
                entries.append(f"0 {'0' * len(expected)}\t{name}\0")
            self.git("update-index", "-z", "--index-info", index=index, data="".join(entries),
                     repository=repository)
            self.checkpoint("stage")
            tree = self.git("write-tree", index=index, repository=repository).strip()
            parents = ["-p", expected] if expected else []
            self.checkpoint("before-commit")
            commit = self.git("commit-tree", tree, *parents,
                              data=f"Publish memory batch\n\nMemory-Batch: {batch}\n",
                              repository=repository,
                              environment={"GIT_AUTHOR_DATE": f"@{int(authored)}"} if authored else None).strip()
            self.git("update-ref", "HEAD", commit, expected or "0" * len(commit), repository=repository)
            if first:
                try:
                    repository.rename(self.root)
                    sync_dir(self.home)
                except OSError as error:
                    # A concurrent note can create the worktree before its Git metadata.
                    if error.errno not in (errno.EEXIST, errno.ENOTEMPTY) or not self.root.is_dir() or self.git_dir.exists():
                        raise
                    (repository / ".git").rename(self.git_dir)
                    sync_dir(self.root)
            self.checkpoint("after-commit")
        self.recover()
        return commit


def parse_jsonl(value):
    return [json.loads(line) for line in value.split("\n") if line]


def read_rows(files, name):
    rows = parse_jsonl(files.get(name, ""))
    if name != LEGACY_SOURCES:
        return rows
    sources = {row["source"] + ":" + row["id"]: row for row in rows}
    for path in sorted(key for key in files if SOURCE_SHARD.fullmatch(key)):
        for row in parse_jsonl(files[path]):
            if "session" in row:
                sources[row["session"]]["seen"].extend(row["seen"])
            else:
                sources[row["source"] + ":" + row["id"]] = {**row, "seen": []}
    return list(sources.values())


def write_source_shards(files, sources):
    files.pop(LEGACY_SOURCES, None)
    for name in list(files):
        if SOURCE_SHARD.fullmatch(name):
            del files[name]
    buckets = {}
    for key, original in sorted(sources.items()):
        bucket = sha256(key.encode()).hexdigest()[0]
        buckets.setdefault(bucket, []).append((key, original))

    for bucket, group in sorted(buckets.items()):
        blob, size, ordinal = [], 0, 0
        for key, original in group:
            row = dict(original)
            seen = row.pop("seen", [])
            rows = ({"session": key, "seen": seen[start:start + SEEN_PER_RECORD]}
                    for start in range(0, len(seen), SEEN_PER_RECORD))
            for document in chain((row,), rows):
                line = dump(document) + "\n"
                weight = len(line.encode())
                if blob and size + weight > SOURCE_SHARD_BYTES:
                    files[f".state/sources/{bucket}-{ordinal:08d}.jsonl"] = "".join(blob)
                    blob, size, ordinal = [], 0, ordinal + 1
                blob.append(line)
                size += weight
        if blob:
            files[f".state/sources/{bucket}-{ordinal:08d}.jsonl"] = "".join(blob)


def set_state(files, sources, pending, aliases):
    write_source_shards(files, sources)
    files[".state/pending.jsonl"] = jsonl(pending[k] for k in sorted(pending))
    files[".state/aliases.json"] = dump(clean(aliases)) + "\n"


def append_report(files, today, counts, details, stats):
    header = " · ".join(f"{k}={v}" for k, v in counts.items())
    log = ["", "- " + header, "- " + dump(stats)]
    retro = []
    for kind, message in details:
        (retro if kind == "to-retro" else log).append("- " + kind + " — " + message)
    filename = f"log/{today}.md"
    files[filename] = files.get(filename, "# Memory runs\n") + "\n".join(log) + "\n"
    if retro:
        filename = f"retro-candidates/{today}.md"
        files[filename] = files.get(filename, "# Retro candidates\n\n") + "\n".join(retro) + "\n"
