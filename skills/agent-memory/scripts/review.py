"""Collect bounded review evidence and publish advisory state."""
from collections import Counter, defaultdict
from datetime import date, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys

from collect import live_repo, path, topic_for
from common import MemoryError, atomic_write, dump, inspect_git
from filter import PRIVATE_KEY, REDACTED, clean, scrub
from pipeline import Budget, Model, identifier, keywords, read_rules
from publish import (BATCH, ENTRY, OID, REVIEW_HASH, REVIEW_STATE, REVIEW_VERDICTS, append_report,
                     entry_items, entry_project, markdown, normalize_review_aliases, review_entries, single,
                     validate_files, validate_review_state)


DOCS = {"SKILL.md", "AGENTS.md", "CLAUDE.md", "DESIGN.md", "README.md"}
PATH_WORD = re.compile(r"(?<![\w./-])(?:[\w.-]+/)*[\w-][\w.-]*\.[a-zA-Z][\w-]*(?![\w./-])")
ABSOLUTE_DATE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
FRAGMENT_BYTES = 1800
REPORT_BYTES = 64 * 1024
REPORT_FIELDS = {"id", "target", "old_hash", "reason", "evidence", "topic", "repo"}


def applied_head(store):
    head = store.head()
    if head:
        applied = store.safe(".state/applied")
        if not applied.is_file() or applied.read_text().strip() != head:
            raise MemoryError("当前记忆批次等待发布器完成对账")
    return head


def resolve_entry(store, files, target):
    if Path(target).is_absolute():
        try:
            target = str(Path(target).relative_to(store.root))
        except ValueError:
            raise MemoryError("条目路径必须位于私有记忆库内") from None
    if not ENTRY.fullmatch(target):
        matches = [name for name in files if ENTRY.fullmatch(name) and Path(name).stem == target]
        if len(matches) != 1:
            raise MemoryError("找不到唯一条目，请用相对路径")
        target = matches[0]
    if target not in files:
        raise MemoryError("找不到指定条目")
    return target


def digest(text):
    return sha256(text.encode()).hexdigest()


def valid_reason(value):
    return (isinstance(value, str) and bool(value.strip()) and len(value.encode()) <= 4096
            and all(ord(char) >= 32 or char in "\n\t" for char in value))


def read_reports(store):
    for candidate in sorted(store.safe("inbox/reports").glob("*.json")):
        if not BATCH.fullmatch(candidate.stem):
            continue
        filename = store.safe(f"inbox/reports/{candidate.name}")
        try:
            fd = os.open(filename, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with os.fdopen(fd, encoding="utf-8") as handle:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    continue
                serialized = handle.read(REPORT_BYTES + 1)
                if len(serialized.encode()) > REPORT_BYTES:
                    continue
                row = json.loads(serialized)
                dump(row).encode()
        except (ValueError, FileNotFoundError):
            continue
        if (isinstance(row, dict) and row.keys() <= REPORT_FIELDS and row.get("id") == candidate.stem
                and isinstance(row.get("target"), str) and ENTRY.fullmatch(row["target"])
                and isinstance(row.get("old_hash"), str) and REVIEW_HASH.fullmatch(row["old_hash"])
                and valid_reason(row.get("reason")) and isinstance(row.get("evidence"), str)
                and (not row["evidence"] or single(row["evidence"], 1024)) and clean(row) == row):
            yield row


def report(store, config, now, target, reason, evidence):
    head = applied_head(store)
    files = store.snapshot(head)
    target = resolve_entry(store, files, target)
    reason, evidence = scrub(reason.strip()), scrub(evidence.strip())
    if not valid_reason(reason) or (evidence and not single(evidence, 1024)):
        raise MemoryError("report 需要原因（最多 4096 字节）和可选单行依据（最多 1024 字符）")
    old_hash = digest(files[target])
    aliases = json.loads(files.get(".state/aliases.json", "{}"))
    for row in read_reports(store):
        if (report_target(row, files, aliases), row["old_hash"], row["evidence"]) == (target, old_hash, evidence):
            print(row["id"])
            return
    rid = identifier(now)
    row = {"id": rid, "target": target, "old_hash": old_hash, "reason": reason, "evidence": evidence}
    cwd = os.getcwd()
    topic, workspace = topic_for(cwd, {}, config)
    if topic and workspace and live_repo(cwd)[1] == workspace and scrub(workspace) == workspace:
        row.update(topic=topic, repo=workspace)
    serialized = dump(row) + "\n"
    if len(serialized.encode()) > REPORT_BYTES:
        raise MemoryError("report 文件过大")
    atomic_write(store.safe(f"inbox/reports/{rid}.json"), serialized)
    print(rid)


def known_repos(files, config):
    state = json.loads(files.get(".state/aliases.json", "{}"))
    for candidate in config.get("known_repos", []):
        root = str(path(candidate))
        if live_repo(root)[0] and scrub(root) == root:
            topic_for(root, state, config)
    repos = {topic: root for root, topic in state.get("keys", {}).items()
             if os.path.isabs(root) and scrub(root) == root and live_repo(root)[1] == root}
    return repos, state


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


def diff_paths(repo, old, head):
    if not isinstance(old, str) or not OID.fullmatch(old) or not head or old == head:
        return []
    delta = inspect_git(repo, "diff", "--no-ext-diff", "--name-status", "-z", "-M", old + ".." + head, "--")
    fields = iter(delta.split("\0"))
    paths = []
    for status in fields:
        if status:
            paths.append(next(fields, ""))
            if status.startswith(("R", "C")):
                paths.append(next(fields, ""))
    return [name for name in paths if name]


def expired(text, today, reviewed=""):
    for match in ABSOLUTE_DATE.finditer(text):
        try:
            if reviewed < date.fromisoformat(match[0]).isoformat() < today.isoformat():
                return True
        except ValueError:
            continue
    return False


def choose(files, state, reports, repos, now, config, topic, force):
    heads = {project: repo_head(root) for project, root in repos.items()}
    diffs = {}
    fast, slow = [], []
    cooldown = now.date() - timedelta(days=min(config.get("review_cooldown_days", 7),
                                               (now.date() - date.min).days))
    for target, (fields, body) in sorted(entry_items(files).items()):
        project = entry_project(target)
        if topic is not None and project != topic:
            continue
        prior = state.get(target, {})
        head, old = heads.get(project), prior.get("repo_head")
        key = (project, old, head)
        if head and key not in diffs:
            diffs[key] = diff_paths(repos[project], old, head)
        changes = diffs.get(key, [])
        text = fields["description"] + "\n" + body
        terms = keywords(text)
        drift = any(name.casefold() in text.casefold()
                    or keywords(str(PurePosixPath(name).with_suffix(""))) & terms for name in changes)
        reviewed = prior.get("last_reviewed", "")
        rank = 0 if reports[target] else 1 if drift else 2 if expired(body, now.date(), reviewed) else None
        item = {"target": target, "old_hash": digest(files[target]), "entry": files[target],
                "project": project, "repo_head": head, "previous": prior}
        if rank is not None:
            fast.append((rank, target, item, changes))
        else:
            if force or not reviewed or reviewed <= cooldown.isoformat():
                slow.append((reviewed, target, item, changes))
    rotation = sorted(slow)[:config.get("review_rotation_limit", 4)]
    return [(item, changes) for _, _, item, changes in
            (sorted(fast) + rotation)[:config.get("review_max_entries", 8)]]


def fragment(root, name, line=1):
    relative = PurePosixPath(name)
    if not name or "\0" in name or relative.is_absolute() or any(
            part == ".." or part == ".git" for part in relative.parts):
        return ""
    root = Path(root)
    filename = root / relative
    try:
        if filename.resolve() != filename:
            return ""
        fd = os.open(filename, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return ""
            limit = 128 * 1024
            data = handle.read(limit + 1)
            if len(data) > limit:
                data = data[:limit].rpartition(b"\n")[0]
    except (OSError, RuntimeError, ValueError):
        return ""
    if b"\0" in data:
        return ""
    text = data.decode("utf-8", errors="replace")
    # Keep source line numbers for private-key blocks, including an open block at EOF.
    text = PRIVATE_KEY.sub(lambda match: REDACTED + "\n" * match[0].count("\n"), text)
    lines = scrub(text).splitlines(keepends=True)
    start = max(0, line - 5)
    value = "".join(lines[start:start + 12])
    return value.encode()[:FRAGMENT_BYTES].decode("utf-8", errors="ignore")


def report_repo(row, config):
    root = row.get("repo")
    if not isinstance(root, str) or "\0" in root or not os.path.isabs(root):
        return ""
    try:
        if Path(root).resolve() != Path(root) or live_repo(root)[1] != root:
            return ""
        expected = row.get("topic")
        if isinstance(expected, str) and expected:
            actual, _ = topic_for(root, {}, config)
            if actual != expected:
                return ""
        return root
    except (OSError, RuntimeError, ValueError):
        return ""


def evidence_for(item, changes, reports, repos, config):
    project = item["project"]
    root = repos.get(project, "")
    fragments = []
    for row in reports:
        has_saved_repo = isinstance(row.get("repo"), str) and bool(row["repo"])
        locator = report_repo(row, config) if has_saved_repo else root
        match = re.fullmatch(r"([^:\n]+?)(?::([0-9]{1,7}))?", row["evidence"])
        if locator and match:
            value = fragment(locator, match[1], int(match[2] or 1))
            if value:
                fragments.append({"report": row["id"], "path": match[1], "text": value})
    result = {"reports": reports, "files": fragments}
    if root:
        names = [name for name in changes if PurePosixPath(name).name in DOCS]
        names.extend(PATH_WORD.findall(item["entry"]))
        for name in list(dict.fromkeys(names))[:12]:
            value = fragment(root, name)
            if value:
                fragments.append({"path": name, "text": value})
        old, head = item["previous"].get("repo_head"), item["repo_head"]
        if head:
            revision = old + ".." + head if old and OID.fullmatch(old) else head
            result["git_log"] = inspect_git(root, "log", "-12", "--format=%h %s", "--name-status",
                                            "-M", revision, "--")[:5000]
        claude = path(config.get("claude_dir") or os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
        encoded = re.sub(r"[^A-Za-z0-9-]", "-", root)
        native = fragment(str(claude.resolve()), f"projects/{encoded}/memory/MEMORY.md")
        if native:
            result["native_memory"] = native
    return result


def unique_rows(rows, key):
    ids = Counter(row.get(key) for row in rows if isinstance(row, dict) and isinstance(row.get(key), str))
    return (row for row in rows if isinstance(row, dict) and isinstance(row.get(key), str)
            and ids[row[key]] == 1)


def settle(answer, selected, state, today):
    review_fields = {"target", "old_hash", "verdict", "note", "verification", "aliases"}
    report_fields = {"id", "target", "old_hash", "disposition"}
    reviews, dispositions = answer.get("reviews"), answer.get("report_dispositions")
    if not isinstance(reviews, list) or not isinstance(dispositions, list):
        return [], [], 0
    targets = {item["target"]: item for item in selected}
    reports = {row["id"]: (item["target"], row) for item in selected for row in item["reports"]}
    accepted = {}
    details = []
    invalid = len(reviews)
    for row in unique_rows(reviews, "target"):
        try:
            dump(row).encode()
        except (ValueError, TypeError, RecursionError):
            continue
        target = row["target"]
        item = targets.get(target)
        verdict, note, verification = row.get("verdict"), row.get("note"), row.get("verification")
        aliases = row.get("aliases", [])
        head = item["repo_head"] if item else None
        if head and isinstance(verification, str):
            verification = verification.replace(head, head[:12])
        checked = {**row, "verification": verification}
        if (not item or row.keys() - review_fields or row.get("old_hash") != item["old_hash"]
                or not isinstance(verdict, str) or verdict not in REVIEW_VERDICTS
                or not single(note, 1000) or not single(verification, 1000)
                or clean(checked) != checked
                or not isinstance(aliases, list) or len(aliases) > 32
                or not all(single(alias, 160) for alias in aliases)):
            continue
        previous = item["previous"]
        labels = normalize_review_aliases([*previous.get("aliases", []), *aliases])
        status = "ok" if verdict == "ok" else "needs-verify"
        result = {"last_reviewed": today, "repo_head": item["repo_head"] or previous.get("repo_head"),
                  "status": status, "note": note.strip(), "aliases": labels}
        if verdict.startswith("suggest-"):
            result["suggestion"] = verdict
        state[target] = result
        accepted[target] = item["old_hash"]
        invalid -= 1
        details.append(("review", markdown(f"{target} · {verdict} · {note} · {verification}")))
    consumed = []
    for row in unique_rows(dispositions, "id"):
        if row["id"] not in reports:
            continue
        target, report = reports[row["id"]]
        if row.keys() != report_fields or clean(row) != row or row["target"] != report["target"]:
            continue
        reviewed = accepted.get(target)
        if reviewed and row.get("old_hash") == report["old_hash"]:
            expected = "checked" if reviewed == report["old_hash"] else "stale"
            if row.get("disposition") == expected:
                consumed.append(row["id"])
    return details, consumed, invalid


def review(store, config, now, *, dry=False, topic=None, force=False, automatic=False):
    def summary(**data):
        print("review " + dump(data), file=sys.stderr if automatic else sys.stdout, flush=True)

    head = applied_head(store)
    files = store.snapshot(head)
    repos, aliases = known_repos(files, config)
    state = initial_state(store, files, aliases)
    reports = defaultdict(list)
    for row in read_reports(store):
        reports[report_target(row, files, aliases)].append(row)
    topic = aliases.get("topics", {}).get(topic, topic)
    choices = choose(files, state, reports, repos, now, config, topic, force)
    if not choices:
        summary(selected=0, calls=0)
        return
    today = now.date().isoformat()
    dispatch = path(config.get("dispatch_home") or str(store.home))
    configured_rules = config.get("global_rules") or str(dispatch / "global" / "AGENTS.md")
    rules_path = Path(os.path.expandvars(configured_rules)).expanduser()
    rules, status = read_rules(rules_path, config.get("rules_bytes", 48000))
    if status.startswith("rules-"):
        summary(selected=len(choices), calls=0, skipped=status)
        return
    budget = Budget(store.home, config, today, review=True)
    model = Model(store, config, budget)
    selected, indexes = [], {}
    for item, changes in choices:
        target, project = item["target"], item["project"]
        index = f"projects/{project}/MEMORY.md"
        trial_indexes = dict(indexes)
        if index in files:
            trial_indexes[project] = files[index]
        entry_reports = reports[target][:20]
        fitted = None
        if not entry_reports:
            candidate = {**item, **evidence_for(item, changes, [], repos, config)}
            payload = {"entries": [*selected, candidate], "project_indexes": trial_indexes, "global_rules": rules}
            size = model.input_size(model.prepare("review", payload))
            if size is not None and budget.fits(size):
                fitted = candidate
        else:
            included = []
            for row in entry_reports:
                trial_reports = [*included, row]
                candidate = {**item, **evidence_for(item, changes, trial_reports, repos, config)}
                payload = {"entries": [*selected, candidate], "project_indexes": trial_indexes, "global_rules": rules}
                size = model.input_size(model.prepare("review", payload))
                if size is not None and budget.fits(size):
                    included = trial_reports
                    fitted = candidate
                else:
                    break
        if fitted is not None:
            indexes = trial_indexes
            selected.append(fitted)
    if not selected:
        summary(selected=0, calls=0, skipped="budget-or-size")
        return
    payload = {"entries": selected, "project_indexes": indexes, "global_rules": rules}
    try:
        answer = model.ask("review", payload)
    except MemoryError as error:
        if not automatic:
            raise
        summary(selected=len(selected), calls=model.calls["review"], failed=scrub(str(error)))
        return
    if answer is None:
        summary(selected=len(selected), calls=0, skipped="budget")
        return
    details, consumed, invalid = settle(answer, selected, state, today)
    if details:
        batch = identifier(now)
        counts = {"review": len(details), "reports": len(consumed)}
        files[REVIEW_STATE] = dump(state) + "\n"
        append_report(files, today, counts, details, {"kind": "review", "invalid_reviews": invalid})
        files[f".state/batches/{batch}.json"] = dump({
            "kind": "review", "reports": sorted(consumed), "notes": [], "sources": [],
            "operations": [], "counts": counts, "time": now.isoformat(),
        }) + "\n"
        if dry:
            validate_files(files)
        else:
            store.commit(files, batch, head)
    summary(selected=len(selected), calls=1, accepted=len(details), reports=len(consumed),
            invalid_reviews=invalid, dry_run=dry)
