"""Validate model operations and publish a recoverable private Git batch."""
from contextlib import contextmanager
from datetime import date
import errno
import fcntl
from hashlib import sha256
from itertools import chain
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
from uuid import uuid4

from common import MemoryError, atomic_write, dump, git_env, jsonl, private_path, sync_dir
from filter import clean, scrub


TYPES = {"user", "feedback", "project", "reference"}
KEY = r"[a-z0-9][a-z0-9-]{0,79}"
ENTRY = re.compile(rf"(?:user|feedback|reference|topics/{KEY})/{KEY}\.md")
BATCH_PATTERN = r"[0-9]{8}T[0-9]{6}\.[0-9a-f]{8}\.[0-9a-f]{8}"
NOTE = re.compile(BATCH_PATTERN + r"\.md")
BATCH = re.compile(BATCH_PATTERN)
# Keep every source an updated entry merges, so reverting a batch can withdraw all of them.
MAX_SOURCES = 20
FIELDS = {"name", "description", "type", "scope", "sources", "confirmed", "expires", "supersedes", "native"}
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


def entry_items(files):
    return {name: parse_entry(value) for name, value in files.items() if ENTRY.fullmatch(name)}


def single(value, limit):
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= limit
            and not any(ord(c) < 32 for c in value))


def markdown(text):
    return text.replace("\\", "\\\\").replace("[", r"\[").replace("]", r"\]").replace("<", "&lt;")


def rebuild_indexes(files, directions, *, legacy_direction=False):
    for name in list(files):
        if name == "MEMORY.md" or re.fullmatch(rf"topics/{KEY}/INDEX\.md", name):
            del files[name]
    topics = {}
    top = ["# Global memory", ""]
    for name, (fields, _) in sorted(entry_items(files).items()):
        label = markdown(fields["name"])
        trigger = markdown(fields["description"])
        if fields["type"] == "project":
            key = name.split("/")[1]
            topics.setdefault(key, []).append(f"- [{label}]({PurePosixPath(name).name}) — {trigger}")
        else:
            top.append(f"- [{label}]({name}) — {trigger}")
    for key, lines in sorted(topics.items()):
        direction = directions.get(key)
        if direction is None and legacy_direction:
            first = next(name for name in sorted(files) if name.startswith(f"topics/{key}/") and ENTRY.fullmatch(name))
            direction = parse_entry(files[first])[0]["description"]
        if direction is None:
            direction = f"{key} 相关决定与事实"
        if not single(direction, 240):
            raise MemoryError("topic 方向无效")
        direction = markdown(direction)
        top.append(f"- [{key}](topics/{key}/INDEX.md) — {direction}")
        files[f"topics/{key}/INDEX.md"] = "\n".join([f"# {key}", "", direction, "", *lines]) + "\n"
    files["MEMORY.md"] = "\n".join(top) + "\n"


def validate_entry(name, fields, body):
    if set(fields) != FIELDS or not single(fields["name"], 100) or not single(fields["description"], 240):
        raise MemoryError("条目名称、触发条件或字段无效")
    category, scope = fields["type"], fields["scope"]
    if category not in TYPES or not ENTRY.fullmatch(name):
        raise MemoryError("条目类型或路径无效")
    expected = "topic:" + name.split("/")[1] if category == "project" else "global"
    if scope != expected or (category != "project" and not name.startswith(category + "/")):
        raise MemoryError("条目路径、类型与 scope 不一致")
    if category == "project" and not name.startswith("topics/"):
        raise MemoryError("project 必须位于 topics")
    sources = fields["sources"]
    if (not isinstance(sources, list) or not 1 <= len(sources) <= MAX_SOURCES
            or not all(single(s, 256) for s in sources)):
        raise MemoryError("条目来源无效")
    try:
        for value in (fields["confirmed"], fields["expires"]):
            if value is not None and date.fromisoformat(value).isoformat() != value:
                raise ValueError
        if fields["confirmed"] is None:
            raise ValueError
    except (TypeError, ValueError):
        raise MemoryError("条目日期无效") from None
    if fields["native"] is not None and not single(fields["native"], 500):
        raise MemoryError("原生记忆溯源无效")
    if fields["supersedes"] is not None and (not isinstance(fields["supersedes"], str)
                                            or not ENTRY.fullmatch(fields["supersedes"])):
        raise MemoryError("supersedes 路径无效")
    if not body or len(body.splitlines()) > 80 or len(body.encode()) > 8192:
        raise MemoryError("条目超过行数或大小上限，或正文为空")


SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def slug(label):
    value = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:50].rstrip("-")
    if value:
        return value
    return "entry-" + sha256(label.encode()).hexdigest()[:12]


def archive(files, name, batch):
    destination = "archive/" + name
    if destination in files:
        destination = f"archive/{batch}/{name}"
    if destination in files:
        raise MemoryError("本批归档路径重复")
    files[destination] = files.pop(name)


def apply_operations(files, operations, evidence, tombstones, aliases, today, batch, *,
                     note_operations=None, accepted=None, times=None):
    directions = json.loads(files.get(".state/directions.json", "{}"))
    counts = {name: 0 for name in ("add", "update", "supersede", "archive", "skip", "conflict", "to-retro")}
    details, history = [], []
    blocked = {row["source_key"] for row in tombstones}

    for old, new in aliases.items():
        visited = {old}
        while new in aliases and new not in visited:
            visited.add(new)
            new = aliases[new]
        if new in visited:
            raise MemoryError("topic 别名形成循环")
        for name in sorted(entry_items(files)):
            if name.startswith(f"topics/{old}/") and old != new:
                renamed = f"topics/{new}/" + Path(name).name
                if renamed in files:
                    if files[renamed] == files[name]:
                        del files[name]
                        continue
                    stem = Path(name).stem[:48]
                    renamed = f"topics/{new}/{stem}-{slug(old)[:16]}.md"
                    if renamed in files:
                        raise MemoryError("topic 别名归并遇到条目路径冲突")
                fields, body = parse_entry(files.pop(name))
                fields["scope"] = "topic:" + new
                files[renamed] = render_entry(fields, body)
        if old in directions and old != new:
            directions.setdefault(new, directions.pop(old))

    for name, (fields, _) in sorted(entry_items(files).items()):
        if fields["expires"] and fields["expires"] <= today:
            archive(files, name, batch)
            counts["archive"] += 1
            history.append({"op": "archive", "path": name, "reason": "expired"})

    acknowledged = note_operations or {}
    for index, operation in enumerate(operations):
        trial = dict(files)
        trial_directions = dict(directions)
        delta = dict.fromkeys(counts, 0)
        new_details, new_history = [], []
        allowed = evidence | {key for key, target in acknowledged.items() if target == index}
        try:
            apply_operation(trial, trial_directions, operation, allowed, blocked, today, batch,
                            delta, new_details, new_history, times or {})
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
                    times=None):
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
    if (not isinstance(sources, list) or not 1 <= len(sources) <= 5
            or not all(isinstance(s, str) and s in evidence for s in sources)):
        raise MemoryError("模型引用了本批以外的来源")
    sources = list(dict.fromkeys(sources))
    if blocked.intersection(sources):
        counts["skip"] += 1
        history.append({"op": "skip", "reason": "withdrawn source", "skip_reason": "withdrawn-source"})
        return
    old = operation.get("target")
    if kind != "add":
        if not isinstance(old, str) or not ENTRY.fullmatch(old):
            raise MemoryError("操作目标路径无效")
        if old not in files:
            counts["skip"] += 1
            history.append({"op": "skip", "reason": "target already absent", "path": old, "skip_reason": "missing-target"})
            return
    if kind == "archive":
        archive(files, old, batch)
        counts[kind] += 1
        history.append({"op": kind, "path": old, "sources": sources})
        return
    category = operation.get("type")
    scope = operation.get("scope")
    if not isinstance(category, str) or category not in TYPES or not isinstance(scope, str):
        raise MemoryError("模型输出的条目类型或 scope 无效")
    name, trigger, claim, why = (operation.get(k) for k in ("name", "description", "claim", "why"))
    if not single(name, 100) or not single(trigger, 240) or not isinstance(claim, str) or not isinstance(why, str):
        raise MemoryError("模型输出的条目内容无效")
    if not claim.strip() or not why.strip():
        raise MemoryError("条目需要命题与理由")
    direction = operation.get("direction")
    if category == "project":
        key = scope.removeprefix("topic:")
        if not scope.startswith("topic:") or not re.fullmatch(KEY, key):
            raise MemoryError("project 的 scope 无效")
        directory = f"topics/{key}"
        if direction is not None and not single(direction, 240):
            raise MemoryError("topic 方向无效")
    else:
        if scope != "global":
            raise MemoryError("user、feedback 和 reference 的 scope 必须为 global")
        if direction is not None:
            raise MemoryError("只有 project 能更新 topic 方向")
        directory = category
    proposed = operation.get("slug")
    stem = proposed if isinstance(proposed, str) and len(proposed) <= 50 and SLUG.fullmatch(proposed) else slug(name)
    target = old if kind == "update" else f"{directory}/{stem}.md"
    # The date the user last said it, not the publish date, so replays and backfills order correctly.
    said = [times[s][:10] for s in sources if (times or {}).get(s)]
    fields = dict(name=name, description=trigger, type=category, scope=scope, sources=sources,
                  confirmed=max(said) if said else today, expires=operation.get("expires"),
                  supersedes=old if kind == "supersede" else None, native=operation.get("native"))
    prior = parse_entry(files[old])[0] if kind == "update" else None
    if prior:
        fields["sources"] = list(dict.fromkeys(sources + prior["sources"]))[:MAX_SOURCES]
        fields["confirmed"] = max(fields["confirmed"], prior["confirmed"])
        fields["supersedes"] = prior["supersedes"]
    body = claim.strip() + "\n\n**Why:** " + why.strip()
    validate_entry(target, fields, body)
    if fields["expires"] and fields["expires"] <= today:
        counts["skip"] += 1
        history.append({"op": "skip", "reason": "already expired", "skip_reason": "expired"})
        return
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
        archive(files, old, batch)
    if scrub(target) != target or scrub(body) != body:
        raise MemoryError("新条目路径或正文复扫发现凭证")
    files[target] = render_entry(fields, body)
    if direction is not None:
        directions[key] = direction
    counts[kind] += 1
    history.append({"op": kind, "path": target, "previous": old, "sources": sources})


def validate_index_limits(files):
    for name, value in files.items():
        if name == "MEMORY.md" or name.endswith("/INDEX.md"):
            if len(value.splitlines()) > 250 or len(value.encode()) > 32768:
                raise MemoryError("索引超过行数或大小上限")
            if scrub(value) != value:
                raise MemoryError("索引复扫发现凭证")


def validate_files(files, *, allow_legacy_indexes=False):
    validate_index_limits(files)
    for name, value in files.items():
        if not managed(name) or scrub(name) != name:
            raise MemoryError("发布路径无效")
        if len(value.encode()) > 16 * 1024 * 1024:
            raise MemoryError("发布文件过大")
        # JSON stores escaped line breaks, so inspect the decoded scalar values.
        if name.endswith(".jsonl"):
            data = parse_jsonl(value)
        elif name.endswith(".json"):
            data = json.loads(value)
            if name.startswith(".state/batches/"):
                notes = data.get("notes") if isinstance(data, dict) else None
                if not isinstance(notes, list) or not all(isinstance(note, str) and NOTE.fullmatch(note) for note in notes):
                    raise MemoryError("批次包含无效 note ID")
        elif ENTRY.fullmatch(name) or name.startswith("archive/"):
            fields, body = parse_entry(value)
            data = [fields, body]
            if ENTRY.fullmatch(name):
                validate_entry(name, fields, body)
        else:
            data = value
        if clean(data) != data:
            raise MemoryError("发布复扫发现凭证")
    projection = dict(files)
    directions = json.loads(files.get(".state/directions.json", "{}"))

    def indexes_match(expected):
        keys = {k for k in files.keys() | expected.keys() if k == "MEMORY.md" or k.endswith("/INDEX.md")}
        return all(files.get(key) == expected.get(key) for key in keys)

    rebuild_indexes(projection, directions)
    if indexes_match(projection):
        return
    if allow_legacy_indexes:
        rebuild_indexes(projection, directions, legacy_direction=True)
        if indexes_match(projection):
            return
    raise MemoryError("两级索引与条目不一致")


def managed(name):
    return (name == "MEMORY.md" or bool(ENTRY.fullmatch(name)) or bool(SOURCE_SHARD.fullmatch(name)) or bool(re.fullmatch(
        rf"topics/{KEY}/INDEX\.md|(?:log|retro-candidates)/[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}\.md|"
        r"\.state/(?:sources|pending|runs|tombstones)\.jsonl|\.state/(?:aliases|directions|note-cursor)\.json",
        name)) or (name.startswith("archive/") and (
            bool(ENTRY.fullmatch(name[len("archive/"):])) or (
                bool(BATCH.fullmatch(name.split("/")[1])) and bool(ENTRY.fullmatch(name.split("/", 2)[-1]))
            ))) or (name.startswith(".state/batches/") and name.endswith(".json")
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
        roots = [".state", "user", "feedback", "reference", "topics", "archive", "log", "retro-candidates"]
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
        validate_files(snapshot, allow_legacy_indexes=True)
        self.checkpoint("materialize")
        for name in sorted(stale):
            target = self.safe(name)
            if target.exists():
                target.unlink()
                sync_dir(target.parent)
            # A topic whose last entry was withdrawn should not leave an empty folder behind.
            folder = target.parent
            if name.startswith("topics/") and folder != self.root and folder.is_dir() and not any(folder.iterdir()):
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
