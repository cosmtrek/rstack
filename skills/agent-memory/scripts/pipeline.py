"""Run the daily memory pipeline and its model budget."""
from collections import Counter, deque
from contextlib import contextmanager
from datetime import datetime
import difflib
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import tempfile
from uuid import uuid4

from collect import (BOT_WORKSPACES, BotSessions, collect, dispatch_ids, excluded_cwd, live_repo,
                     no_memory_status, path, t3_userdata_path, topic_for)
from common import MARKER, SKILL, MemoryError, atomic_write, dump, inspect_git, jsonl, private_path
from filter import clean, scrub
from publish import (PENDING_CANDIDATES, REVIEW_STATE, TYPES, apply_operations, append_report, entry_items,
                     entry_project, initial_state, migrate_aliases, read_rows, repo_head, scope_project, set_state,
                     validate_candidate_body, validate_files,
                     validate_pending_candidate)


def identifier(now):
    random = uuid4().hex[:16]
    return now.strftime("%Y%m%dT%H%M%S") + "." + random[:8] + "." + random[8:]


def read_private(pathname, limit):
    try:
        with Path(pathname).open("rb") as file:
            return scrub(file.read(limit).decode("utf-8", errors="replace"))
    except OSError:
        return ""


def read_rules(filename, limit):
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        # A dangling link or inaccessible destination is distinct from no rules.
        try:
            filename.lstat()
        except FileNotFoundError:
            return "", "absent"
        except OSError:
            pass
        return "", "rules-unreadable"
    except OSError:
        return "", "rules-unreadable"
    try:
        with os.fdopen(fd, "rb") as file:
            before = os.fstat(file.fileno())
            if not stat.S_ISREG(before.st_mode):
                return "", "rules-unreadable"
            content = file.read(limit + 1)
            after = os.fstat(file.fileno())
        if (len(content) > limit or len(content) != before.st_size or
                (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
            return "", "rules-incomplete"
        return scrub(content.decode("utf-8")), "complete"
    except (OSError, UnicodeError):
        return "", "rules-unreadable"


def latest_model():
    codex = path(os.environ.get("CODEX_HOME") or "~/.codex")
    try:
        data = json.loads((codex / "models_cache.json").read_text())
        pattern = re.compile(r"gpt-(\d+(?:\.\d+)*)-sol")
        available = [(tuple(map(int, m[1].split("."))), item["slug"])
                     for item in data.get("models", []) if item.get("visibility", "list") == "list"
                     and (m := pattern.fullmatch(item.get("slug", "")))]
        if available:
            return max(available)[1]
    except (OSError, ValueError, TypeError):
        pass
    return ""


MODEL_INPUT_BYTES = 120000
HINT_BYTES = 128
CONSOLIDATE_SAFETY_BYTES = 256
OMISSION = "[... omitted ...]"


def prepare_prompt(stage, payload):
    return MARKER + "\n" + (SKILL / "prompts" / (stage + ".md")).read_text() + "\n" + dump(clean(payload))


class Budget:
    def __init__(self, home, config, today, *, review=False):
        self.max_tokens = config.get("daily_tokens", 750000)
        self.retry_limit = 0 if review else config.get("model_retries", 1)
        self.review = review
        self.review_limit = int(self.max_tokens * config.get("review_budget_ratio", 0.10))
        self.review_spent = 0
        self.reserve = config.get("output_token_reserve", 8192)
        self.minimum = min(self.reserve, 128)
        self.today = today
        self.ledger = private_path(home, home / "memory-budget.json")
        self.lock = private_path(home, home / ".memory-budget.lock")
        self.spent = self.read().get(today, 0)
        if review:
            self.review_spent = self.read(reviews=True).get(today, 0)

    def read(self, *, reviews=False):
        try:
            ledger = json.loads(self.ledger.read_text())
        except FileNotFoundError:
            return {}
        if reviews:
            return ledger.get("review_days", {})
        return {ledger["date"]: ledger["tokens"], **ledger.get("days", {})}

    @contextmanager
    def update(self):
        self.ledger.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.lock, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            for temp in self.ledger.parent.glob(".budget-write-*"):
                if temp.is_file() and not temp.is_symlink():
                    temp.unlink(missing_ok=True)
            days = self.read()
            self.spent = days.get(self.today, 0)
            reviews = self.read(reviews=True)
            self.review_spent = reviews.get(self.today, 0)
            yield
            if days.get(self.today, 0) != self.spent or reviews.get(self.today, 0) != self.review_spent:
                days[self.today] = self.spent
                days = dict(sorted(days.items())[-7:])
                latest = max(days)
                if self.review_spent:
                    reviews[self.today] = self.review_spent
                ledger = {"date": latest, "tokens": days[latest], "days": days}
                if reviews:
                    ledger["review_days"] = {day: reviews[day] for day in days if day in reviews}
                atomic_write(self.ledger, dump(ledger) + "\n",
                             prefix=".budget-write-")

    def fits(self, input_size, retain=0):
        needed = input_size + self.minimum
        return (self.spent + needed + retain <= self.max_tokens
                and (not self.review or self.review_spent + needed <= self.review_limit))

    def reserve_call(self, input_size, retain):
        with self.update():
            available = self.max_tokens - self.spent - input_size - retain
            if self.review:
                available = min(available, self.review_limit - self.review_spent - input_size)
            if available < self.minimum:
                return None
            output = min(self.reserve, available)
            self.spent += input_size + output
            if self.review:
                self.review_spent += input_size + output
            return output

    def reconcile(self, reserved, usage):
        if usage is None:
            return
        with self.update():
            self.spent += usage - reserved
            if self.review:
                self.review_spent += usage - reserved


class Model:
    def __init__(self, store, config, budget):
        self.store = store
        self.config = config
        self.budget = budget
        self.sessions = set()
        self.calls = Counter()
        self.name = os.environ.get("MEMORY_MODEL") or config.get("model") or latest_model() or "gpt-6.2-sol"
        self.command = shlex.split(os.environ.get("MEMORY_CODEX_COMMAND", "codex"))
        if not self.command:
            raise MemoryError("模型命令为空")

    def prepare(self, stage, payload):
        return prepare_prompt(stage, payload)

    def input_size(self, prompt):
        size = len(prompt.encode()) + HINT_BYTES
        return size if size <= MODEL_INPUT_BYTES else None

    def ask(self, stage, payload, retain=0):
        prompt = self.prepare(stage, payload)
        input_size = self.input_size(prompt)
        if input_size is None:
            return None
        error = None
        for _ in range(1 + self.budget.retry_limit):
            output = self.budget.reserve_call(input_size, retain)
            if output is None:
                if error:
                    raise error
                return None
            instructions, data = prompt.rsplit("\n", 1)
            prompt_with_hint = instructions + f"\nAim for at most {output} output tokens.\n" + data
            self.calls[stage] += 1
            try:
                return self.invoke(prompt_with_hint, input_size + output, stage)
            except MemoryError as problem:
                error = problem
        raise error

    def account_usage(self, output, reserved):
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        total, available = 0, False
        for line in (output or "").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict) or event.get("type") not in ("turn.completed", "turn.failed"):
                continue
            usage = event.get("usage") or {}
            parts = [usage.get(name) for name in ("input_tokens", "output_tokens")] if isinstance(usage, dict) else []
            if len(parts) == 2 and all(type(value) is int and value >= 0 for value in parts):
                total += sum(parts)
                available = True
        self.budget.reconcile(reserved, total if available else None)

    def invoke(self, prompt, reserved, stage):
        args = self.command + [
            "-a", "never", "exec", "--ephemeral", "-s", "read-only",
            "-c", "mcp_servers={}", "-c", 'web_search="disabled"',
            "--skip-git-repo-check", "--json",
        ]
        if stage == "review":
            args.extend(["--disable", "shell_tool", "--disable", "unified_exec",
                         "--disable", "multi_agent", "--disable", "multi_agent_v2"])
        args.extend(["-m", self.name])
        args.extend(["--", "-"])
        self.store.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(prefix=".memory-model-", dir=self.store.home) as cwd:
                result = subprocess.run(args, cwd=cwd, input=prompt, capture_output=True,
                                        text=True, encoding="utf-8", errors="replace",
                                        timeout=self.config.get("model_timeout", 240))
        except subprocess.TimeoutExpired as error:
            self.account_usage(error.stdout, reserved)
            raise MemoryError("Codex 调用超时") from None
        except OSError:
            self.budget.reconcile(reserved, 0)
            raise MemoryError("无法启动 Codex") from None
        if result.returncode in (126, 127):
            # The shell could not run codex or its runtime, so no tokens were used.
            self.budget.reconcile(reserved, 0)
            raise MemoryError(f"Codex 退出码 {result.returncode}（找不到 codex 或 node，检查定时任务的 PATH）")
        self.account_usage(result.stdout, reserved)
        if result.returncode:
            detail = (result.stderr + "\n" + result.stdout).lower()
            indicators = ("read-only file system (os error 30)", "bwrap", "operation not permitted", "landlock", "sandbox",
                          "failed to create", "connection refused", "authentication", "failed to connect",
                          "not supported when using codex", "model is not supported")
            diagnostic = next((label for label in indicators if label in detail), "")
            suffix = f"（{diagnostic}）" if diagnostic else ""
            raise MemoryError(f"Codex 退出码 {result.returncode}{suffix}")
        answer = None
        try:
            # The stub can return the same JSON result directly.
            try:
                direct = json.loads(result.stdout)
            except ValueError:
                direct = None
            if isinstance(direct, dict) and any(key in direct for key in ("candidates", "operations", "reviews")):
                answer = direct
            else:
                for line in result.stdout.splitlines():
                    event = json.loads(line)
                    if event.get("type") == "thread.started" and isinstance(event.get("thread_id"), str):
                        self.sessions.add(scrub(event["thread_id"]))
                    if event.get("type") == "item.completed":
                        item = event.get("item") or {}
                        if item.get("type") == "agent_message":
                            answer = item["text"]
                if isinstance(answer, str):
                    answer = json.loads(answer)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise MemoryError("Codex 未返回有效结构化 JSON") from None
        if not isinstance(answer, dict) or (stage == "distill" and clean(answer) != answer):
            raise MemoryError("Codex 返回的结构无效或含凭证")
        return answer


def inferred_candidates(answer, turns, context):
    values = answer.get("candidates")
    if not isinstance(values, list) or len(values) > 50:
        raise MemoryError("distill 候选列表无效")
    by_id = {turn["key"]: turn for turn in turns}
    for row in values:
        required = {"type", "scope", "claim"}
        body_fields = {"why", "how"}
        if (not isinstance(row, dict) or row.keys() - required - body_fields - {"evidence"}
                or not all(isinstance(row.get(k), str) and row[k].strip()
                           for k in required | (row.keys() & body_fields))):
            raise MemoryError("distill 候选格式无效")
        if row["type"] not in TYPES:
            raise MemoryError("distill 候选类型无效")
        if row["type"] in ("feedback", "project") and "why" not in row:
            raise MemoryError("distill 候选缺少理由")
        evidence = row.get("evidence")
        if (not isinstance(evidence, dict) or evidence.keys() - {"key", "quote", "confirmed_statement"}
                or not isinstance(evidence.get("key"), str)):
            raise MemoryError("distill 缺少可核对的来源")
        turn = by_id.get(evidence["key"])
        quote = evidence.get("quote")
        if (turn is None or not isinstance(quote, str) or not quote.strip()
                or quote not in turn["user"] or (turn.get("excerpted") and OMISSION in quote)):
            raise MemoryError("distill 来源无法定位到本批用户消息")
        validate_candidate_body(row, turn["user"])
        confirmation = evidence.get("confirmed_statement")
        earlier = ([context] if context else []) + [item for item in turns if item["offset"] < turn["offset"]]
        if confirmation is not None and (not isinstance(confirmation, str) or not confirmation.strip()
                                         or not any(confirmation in t["answer"] for t in earlier)):
            raise MemoryError("distill 的确认命题无法定位")
        row["said_at"] = said_at(turn.get("time"))
    return values


def distill_results(response, sessions, topic, known_topics, skips):
    """Validate the entire response before any session can advance."""
    grouped = len(sessions) > 1
    if grouped:
        results = response.get("candidates")
        if not isinstance(results, list) or len(results) != len(sessions):
            raise MemoryError("distill 分组候选列表无效")
    else:
        results = [response.get("candidates")]
    validated = []
    for values, session in zip(results, sessions):
        items = inferred_candidates({"candidates": values}, session["turns"], session["context"])
        valid_items, referenced_projects = [], set()
        for item in items:
            try:
                project = scope_project(item["scope"], known_topics)
            except MemoryError:
                if grouped:
                    raise
                skips["invalid-candidate"] += 1
                continue
            if project:
                referenced_projects.add(project)
            item["topic"] = topic
            identity = [item["evidence"]["key"], item["type"], item["scope"], item["claim"]]
            item["candidate_id"] = "cand:" + sha256(dump(identity).encode()).hexdigest()[:16]
            valid_items.append(item)
        validated.append((valid_items, referenced_projects))
    return validated


def said_at(timestamp):
    """When the user said it, to the minute; consolidate orders statements by it."""
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp).astimezone().isoformat(timespec="minutes")


NATIVE_FILE_BYTES = 1800
NATIVE_FILES_PER_DIRECTORY = 6


def repo_context(repo, config):
    main, top = live_repo(repo)
    if not main:
        return {}
    claude = path(config.get("claude_dir") or os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
    sources = []
    for directory in sorted({main, top}):
        encoded = re.sub(r"[^A-Za-z0-9-]", "-", directory)
        memory = claude / "projects" / encoded / "memory"
        try:
            md_files = sorted(memory.glob("*.md"))
        except OSError:
            md_files = []
        sources.append({scrub(str(file)): read_private(file, NATIVE_FILE_BYTES) for file in md_files})
    rules = {}
    names = ["AGENTS.md", "CLAUDE.md", "README.md", "DESIGN.md", "docs/README.md"]
    for filename in names:
        content = read_private(Path(top) / filename, 2400)
        if content:
            rules[filename] = content
    return {"native": sources, "repository_docs": rules,
            "tracked_files": inspect_git(top, "ls-files")[:3000],
            "recent_commits": inspect_git(top, "log", "-12", "--format=%s")[:1200]}


def show_diff(before, after, limit=240):
    delta = []
    for name in sorted(before.keys() | after.keys()):
        if name.startswith(".state/") or name.startswith("log/") or before.get(name) == after.get(name):
            continue
        delta.extend(difflib.unified_diff(before.get(name, "").splitlines(), after.get(name, "").splitlines(),
                                          fromfile="old/" + name, tofile="new/" + name, lineterm=""))
    if delta:
        print("\n".join(delta[:limit]))
        if len(delta) > limit:
            print("…（差异样例已截断）")
    else:
        print("记忆条目与索引无变化。")


def remember_pending(pending, session, reason):
    pending[session["key"]] = {"key": session["key"], "path": session["state"]["path"],
                               "path_id": session["state"]["path_id"], "first": session["first"], "reason": reason, "since": session["state"]["since"]}


def partial_checkpoint(candidate, sent, blocked):
    """Record completed evidence without advancing across an unfinished group."""
    omitted = [turn for turn in candidate["turns"] if turn["key"] not in sent and turn["key"] not in blocked]
    stop_before = omitted[0]["offset"]
    boundary = next((turn for turn in reversed(candidate["turns"]) if turn["offset"] < stop_before), None)
    checkpoint = candidate["checkpoint"] if boundary is None else {
        "offset": boundary["offset"], "fingerprint": boundary["fingerprint"],
        "context": evidence_turn(boundary, 8000),
    }
    remaining = {turn["key"] for turn in omitted}
    state = candidate["state"]
    return {**state, **checkpoint, "seen": [key for key in state["seen"] if key not in remaining]}


def select_sessions(candidates, maximum, ready=lambda turn: True):
    eligible = [candidate for candidate in candidates if any(map(ready, candidate["turns"]))]
    pending = sorted((c for c in eligible if c["was_pending"]), key=lambda c: c["first"])
    # Oldest first in both queues, so a later statement is always published after an earlier one.
    fresh = sorted((c for c in eligible if not c["was_pending"]), key=lambda c: c["first"])
    # When both queues have work, start with the oldest pending session and
    # alternate so fresh work progresses during a backlog.
    selected = []
    while len(selected) < maximum and (pending or fresh):
        for queue in (pending, fresh):
            if queue and len(selected) < maximum:
                selected.append(queue.pop(0))
    return selected


def excerpt(value, limit):
    """Keep independently readable ends of already-filtered text."""
    encoded = value.encode()
    if len(encoded) <= limit:
        return value
    first = limit * 2 // 3
    return (encoded[:first].decode("utf-8", errors="ignore")
            + "\n" + OMISSION + "\n" + encoded[-(limit - first):].decode("utf-8", errors="ignore"))


def evidence_turn(turn, limit):
    user, answer = turn["user"], turn["answer"]
    new_user, new_answer = excerpt(user, limit * 3 // 4), excerpt(answer, limit // 4)
    if (new_user, new_answer) == (user, answer):
        return turn
    return {**turn, "user": new_user, "answer": new_answer, "excerpted": True}


def keywords(value):
    result = set(re.findall(r"[a-z0-9][a-z0-9-]{2,}", value.casefold()))
    for word in re.findall(r"[\u3400-\u9fff]{2,}", value):
        result.update(word[index:index + 2] for index in range(len(word) - 1))
    return result


def bounded_records(ranked, max_items, byte_limit):
    result = []
    for _, value in sorted(ranked, key=lambda row: row[0]):
        cost = len(dump(value).encode()) + 3
        if len(result) >= max_items:
            break
        if cost <= byte_limit:
            result.append(value)
            byte_limit -= cost
    return result


def select_native(sources, terms):
    indexes, ranked = {}, []
    for directory in sources:
        for name, body in directory.items():
            if Path(name).name == "MEMORY.md":
                indexes[name] = body
                continue
            matched = len(terms & keywords(body))
            if matched:
                ranked.append(((-matched, name), (name, body)))
    slots = NATIVE_FILES_PER_DIRECTORY * len(sources) - len(indexes)
    return {**indexes, **dict(bounded_records(ranked, slots, slots * NATIVE_FILE_BYTES))}


def consolidation(files, rules, withdrawn, candidates, contexts, notes, known_topics, *, prepare=prepare_prompt):
    source_keys = {row["evidence"]["key"] for row in candidates} | {"note:" + key for key in notes}
    scopes = {row["scope"] for row in candidates}
    related = {scope.removeprefix("topic:") for scope in scopes if scope.startswith("topic:")}
    for value in notes.values():
        hint = re.match(r"^Topic hint: ([a-z0-9-]+)\n", value)
        if hint:
            related.add(hint[1])
    related.update(contexts)
    candidate_terms = keywords(" ".join(row.get(key, "") for row in candidates for key in ("claim", "why", "how")))
    terms = candidate_terms | keywords(" ".join(notes.values()))
    ranks = {"topics": [], "global_entries": []}
    for name, (fields, body) in entry_items(files).items():
        topic = entry_project(name)
        matched = len(terms & keywords(fields["name"] + " " + fields["description"] + " " + body))
        related_topic = topic in related
        if not matched and not related_topic:
            continue
        section = "topics" if topic else "global_entries"
        rank = (not matched, not related_topic, -matched, name)
        ranks[section].append((rank, (name, {"name": fields["name"], "description": fields["description"],
                                           "type": fields["type"], "confirmed": fields["confirmed"],
                                           "body": excerpt(body, 1800)})))
    withdrawals = []
    for index, row in enumerate(withdrawn):
        exact = row["source_key"] in source_keys
        match = len(terms & keywords(row["claim"][:2000]))
        same_scope = row["scope"] in scopes or row["scope"].removeprefix("topic:") in related
        if exact or match or same_scope or (notes and row["scope"] == "global"):
            withdrawals.append(((not exact, not same_scope, -match, -index),
                                {**row, "claim": excerpt(row["claim"], 900)}))
    payload = {
        "candidates": candidates, "notes": {"note:" + k: v for k, v in notes.items()},
        "index": files.get("MEMORY.md", ""),
        "global_rules": rules,
        "known_topics": sorted(known_topics),
    }
    topic_indexes = [(key, (key, excerpt(files[f"projects/{key}/MEMORY.md"], 12000)))
                     for key in sorted(related) if f"projects/{key}/MEMORY.md" in files]
    context_rows = [
        (key, (key, {**value, "native": select_native(value["native"], candidate_terms)} if value else value))
        for key, value in contexts.items()
    ]
    sections = (
        ("withdrawn", withdrawals, 15, 6500, False),
        ("topics", ranks["topics"], 24, 24000, True),
        ("global_entries", ranks["global_entries"], 10, 7000, True),
        ("topic_indexes", topic_indexes, 4, 16000, True),
        ("contexts", context_rows, 5, 21000, True),
    )
    for section, _, _, _, as_map in sections:
        payload[section] = {} if as_map else []

    def prepared_bytes():
        return len(prepare("consolidate", payload).encode()) + HINT_BYTES

    # Include the actual prompt header, filtered payload, and empty section keys.
    size = prepared_bytes()
    if size > MODEL_INPUT_BYTES and payload["index"]:
        payload["index"] = ""
        size = prepared_bytes()
    remaining = max(0, MODEL_INPUT_BYTES - size - CONSOLIDATE_SAFETY_BYTES)
    for section, ranked, count, cap, as_map in sections:
        selected = bounded_records(ranked, count, min(cap, remaining))
        value = dict(selected) if as_map else selected
        payload[section] = value
        remaining = max(0, remaining - len(dump(clean(value)).encode()) + 2)
    # Admission and invocation use the same prepared prompt size. Trim lowest
    # priority records first if serialization differs from the estimates.
    size = prepared_bytes()
    for section, _, _, _, as_map in reversed(sections):
        if size <= MODEL_INPUT_BYTES:
            break
        value = payload[section]
        while value and size > MODEL_INPUT_BYTES:
            if as_map:
                value.popitem()
            else:
                value.pop()
            size = prepared_bytes()
    return payload


def acknowledgements(replies, operations, sources_by_id, skips, invalid):
    if not isinstance(replies, list):
        skips[invalid] += 1
        return {}
    acknowledged, repeated = {}, set()
    for reply in replies:
        if not isinstance(reply, dict) or clean(reply) != reply:
            skips[invalid] += 1
            continue
        identifier = reply.get("id")
        index = reply.get("operation")
        if not isinstance(identifier, str) or identifier not in sources_by_id:
            skips[invalid] += 1
            continue
        if identifier in repeated:
            acknowledged.pop(identifier, None)
            skips[invalid] += 1
            continue
        repeated.add(identifier)
        if type(index) is not int or not 0 <= index < len(operations):
            skips[invalid] += 1
            continue
        operation = operations[index]
        disposition = reply.get("disposition")
        if (not isinstance(operation, dict) or not isinstance(disposition, str)
                or operation.get("op") != disposition):
            skips[invalid] += 1
            continue
        sources = operation.get("sources")
        if disposition not in ("skip", "conflict", "to-retro") and (
                not isinstance(sources, list) or sources_by_id[identifier] not in sources):
            skips[invalid] += 1
            continue
        acknowledged[identifier] = index
    return acknowledged


CANDIDATE_RETRIES = 3


def settle_candidates(pending, distilled, acknowledged, accepted, skips, details):
    for item in distilled:
        key = item["candidate_id"]
        previous = pending.pop(key, None)
        if acknowledged.get(key) in accepted:
            continue
        skips["candidate-unconfirmed"] += 1
        retries = previous["retries"] + 1 if previous else 0
        if retries >= CANDIDATE_RETRIES:
            skips["candidate-retry-limit"] += 1
            details.append(("skip", f"{key}: candidate retry limit reached"))
        else:
            # The distill evidence was already verified. Persist only its locator.
            candidate = previous["candidate"] if previous else {
                **item, "evidence": {"key": item["evidence"]["key"]},
            }
            pending[key] = {"candidate": candidate, "retries": retries}


def note_context(value, config):
    hint, boundary, body = value.partition("\n")
    match = re.fullmatch(r"Topic hint: ([a-z0-9-]+)", hint)
    if not boundary or match is None:
        return "", "", value
    locator, _, rest = body.partition("\n")
    if not locator.startswith("Repository locator: "):
        return match[1], "", value
    try:
        workspace = json.loads(locator.removeprefix("Repository locator: "))
    except ValueError:
        workspace = None
    repo = ""
    if (isinstance(workspace, str) and "\x00" not in workspace and Path(workspace).is_absolute()
            and scrub(workspace) == workspace):
        try:
            resolved = Path(workspace).resolve()
            if str(resolved) == workspace and live_repo(workspace)[1] == workspace:
                topic, _ = topic_for(workspace, {}, config)
                if topic == match[1]:
                    repo = workspace
        except (OSError, RuntimeError, ValueError):
            pass
    return match[1], repo, hint + "\n" + rest


def rotated_notes(notes, cursor):
    names = sorted(notes)
    after, through = cursor.get("after", ""), cursor.get("through", "")
    remaining = [name for name in names if after < name <= through]
    # Freeze the upper bound for each sweep so continuous arrivals cannot
    # postpone revisiting the head of the queue indefinitely.
    return (remaining, through) if remaining else (names, names[-1] if names else "")


def run(store, config, now, since, dry, explicit_since=False, until=None):
    summary = {"distill_calls": 0, "consolidate_calls": 0, "candidates": 0, "oversized_turns": 0,
               "collect": {}, "skips": Counter(), "deferred": Counter(), "operations": {}}
    try:
        run_batch(store, config, now, since, dry, explicit_since, summary, until)
    except (MemoryError, OSError, ValueError, subprocess.SubprocessError):
        summary["failed"] = True
        raise
    finally:
        print("summary " + dump(summary), flush=True)
    return summary


def run_batch(store, config, now, since, dry, explicit_since, summary, until=None):
    def ready(turn):
        # --until replays history in order: later turns wait for a later run.
        return until is None or turn["time"] is None or turn["time"] < until

    head = store.head()
    before = store.snapshot(head)
    files = dict(before)
    sources = {row["source"] + ":" + row["id"]: row for row in read_rows(files, ".state/sources.jsonl")}
    pending = {row["key"]: row for row in read_rows(files, ".state/pending.jsonl")}
    aliases = json.loads(files.get(".state/aliases.json", "{}"))
    tombstones = read_rows(files, ".state/tombstones.jsonl")
    blocked = {row["source_key"] for row in tombstones}
    pending_candidates = {}
    pending_rows = read_rows(files, PENDING_CANDIDATES)
    saved_contexts = {}
    if pending_rows:
        for source in sources.values():
            context = source.get("context")
            if isinstance(context, dict) and isinstance(context.get("key"), str):
                original = context.get("user")
                if isinstance(original, str):
                    saved_contexts[context["key"]] = original
    for row in pending_rows:
        try:
            validate_pending_candidate(row)
            item = row["candidate"]
            validate_candidate_body(item, saved_contexts.get(item["evidence"]["key"], ""))
        except MemoryError:
            summary["skips"]["invalid-pending-candidate"] += 1
            continue
        if item["evidence"]["key"] not in blocked:
            pending_candidates[item["candidate_id"]] = row
    dispatch_home = path(config.get("dispatch_home") or str(store.home))
    dispatch_roots = [dispatch_home / "state" / "delegate" / "runs"]
    runs = read_rows(files, ".state/runs.jsonl")
    if runs and not explicit_since:
        since = min(since, datetime.fromisoformat(runs[-1]["time"]).timestamp())
    own_sessions = {session for row in runs for session in row.get("model_sessions", ())}
    known_cwds = {key: row.get("cwd", "") for key, row in sources.items() if isinstance(row.get("cwd"), str)}
    bots = BotSessions(*t3_userdata_path(config))
    stats, candidates, pending = collect(config, sources, pending, aliases, since, now.timestamp(), dispatch_roots,
                                         own_sessions, bots=bots)
    deferred_pending_candidates = set()
    if pending_candidates:
        exclusion = config.get("exclude_cwd_globs", ["/tmp", os.environ.get("TMPDIR", "")])
        exclusion = [os.path.normpath(os.path.expanduser(os.path.expandvars(glob))) for glob in exclusion if glob]
        delegated = dispatch_ids(dispatch_roots)
        for cid, row in list(pending_candidates.items()):
            ev_key = row["candidate"]["evidence"]["key"]
            src, sep1, rest = ev_key.partition(":")
            sid, sep2, _ = rest.rpartition(":")
            if not (sep1 and sep2):
                src, sid = "", ""
            session_key = f"{src}:{sid}" if src and sid else ""
            cwd = (sources.get(session_key, {}).get("cwd") or known_cwds.get(session_key, "")) if session_key else ""
            removed_by_collect = session_key in known_cwds and session_key not in sources
            bot_reason = bots.classify(src, sid, cwd) if src and sid else ""
            marker_status = no_memory_status(cwd) if cwd else ""
            if (removed_by_collect
                    or bot_reason in ("t3-bot", "t3-workspace")
                    or marker_status == "no-memory"
                    or (src, sid) in delegated
                    or (src == "codex" and sid in own_sessions)
                    or (cwd and (excluded_cwd(cwd, BOT_WORKSPACES)
                                 or excluded_cwd(cwd, exclusion)))):
                pending_candidates.pop(cid, None)
                summary["skips"]["excluded-pending-candidate"] += 1
            elif bot_reason == "t3-pending" or marker_status == "unreadable":
                deferred_pending_candidates.add(cid)
                reason_key = "t3-pending" if bot_reason == "t3-pending" else "unreadable"
                summary["deferred"][reason_key] = summary["deferred"].get(reason_key, 0) + 1
    summary["collect"] = dict(stats)
    print("collect " + dump(dict(stats)), flush=True)
    print("filter " + dump({"eligible_sessions": stats["eligible"], "complete_turns": stats["complete_turns"]}),
          flush=True)
    today = now.date().isoformat()
    batch = identifier(now)
    budget = Budget(store.home, config, today)
    model = Model(store, config, budget)
    waiting_notes = {name: text for name, text in store.notes() if "note:" + name not in blocked}
    if dry and head:
        for filename, value in before.items():
            if filename.startswith(".state/batches/"):
                for name in json.loads(value)["notes"]:
                    waiting_notes.pop(name, None)
    configured_rules = config.get("global_rules") or str(dispatch_home / "global" / "AGENTS.md")
    rules, rule_status = read_rules(Path(os.path.expandvars(configured_rules)).expanduser(),
                                    config.get("rules_bytes", 48000))
    summary["global_rules"] = rule_status
    skips = summary["skips"]
    reasons, failures = {}, []
    notes, contexts = {}, {}
    for repository in config.get("known_repos", []):
        topic_for(str(path(repository)), aliases, config)
    cursor_path = ".state/note-cursor.json"
    note_inputs, through = {}, ""
    if not rule_status.startswith("rules-"):
        cursor = json.loads(files.get(cursor_path, "{}"))
        queue, through = rotated_notes(waiting_notes, cursor)
        # Register verified note repositories before projecting aliases and building model context.
        for name in queue[:config.get("max_notes", 40)]:
            hint, repo, body = note_context(waiting_notes[name], config)
            topic = topic_for(repo, aliases, config)[0] if repo else hint
            note_inputs[name] = (hint, topic, repo, body)
    topic_aliases = aliases.get("topics", {})
    if topic_aliases:
        moves = migrate_aliases(files, topic_aliases)
        if moves:
            aliases.setdefault("entry_moves", {}).update(moves)
    known_topics = {}
    for repo, key in aliases.get("keys", {}).items():
        if "[REDACTED]" in repo:
            continue
        if key not in known_topics or (live_repo(known_topics[key])[1] != known_topics[key] and live_repo(repo)[1] == repo):
            known_topics[key] = repo
    for candidate in candidates:
        topic = candidate["topic"]
        if topic:
            topic = topic_aliases.get(topic, topic)
            candidate["topic"] = candidate["state"]["topic"] = topic
            if topic not in known_topics or live_repo(candidate["repo"])[1] == candidate["repo"]:
                known_topics[topic] = candidate["repo"]
    pick_limit = config.get("max_sessions", 40)
    picks = select_sessions(candidates, pick_limit, ready)
    distilled = []
    for session in candidates:
        if session["turns"] and not any(map(ready, session["turns"])):
            reasons[session["key"]] = "until"
    if rule_status.startswith("rules-"):
        for session in candidates:
            if session["turns"]:
                reasons[session["key"]] = rule_status
        picks = []
    else:
        for cid, row in pending_candidates.items():
            if cid in deferred_pending_candidates:
                continue
            item = row["candidate"]
            if until is not None and item["said_at"] and datetime.fromisoformat(item["said_at"]).timestamp() >= until:
                continue
            topic = item["topic"]
            target = item["scope"].removeprefix("topic:") if item["scope"].startswith("topic:") else ""
            topic = topic_aliases.get(topic, topic)
            target = topic_aliases.get(target, target)
            candidate = {**item, "topic": topic, "scope": f"topic:{target}" if target else "global"}
            augmented_contexts = dict(contexts)
            for project in (topic, target):
                if project in known_topics and project not in augmented_contexts:
                    augmented_contexts[project] = repo_context(known_topics[project], config)
            payload = consolidation(files, rules, tombstones, distilled + [candidate],
                                    augmented_contexts, notes, known_topics, prepare=model.prepare)
            size = model.input_size(model.prepare("consolidate", payload))
            if size is not None and budget.fits(size):
                distilled.append(candidate)
                contexts = augmented_contexts
            else:
                skips["candidate-oversize" if size is None else "candidate-budget"] += 1
        for name, (hint, topic, repo, body) in note_inputs.items():
            topic = topic_aliases.get(topic, topic)
            if topic != hint:
                body = f"Topic hint: {topic}\n" + body.partition("\n")[2]
            augmented_notes = {**notes, name: body}
            augmented_contexts = dict(contexts)
            repo = repo or known_topics.get(topic)
            if repo and topic not in contexts:
                augmented_contexts[topic] = repo_context(repo, config)
            payload = consolidation(files, rules, tombstones, distilled, augmented_contexts, augmented_notes,
                                    known_topics, prepare=model.prepare)
            size = model.input_size(model.prepare("consolidate", payload))
            if size is not None and budget.fits(size):
                notes, contexts = augmented_notes, augmented_contexts
            else:
                skips["note-oversize" if size is None else "note-budget"] += 1
        if note_inputs:
            files[cursor_path] = dump({"after": next(reversed(note_inputs)), "through": through}) + "\n"

    seen_candidates = set(pending_candidates)
    succeeded, contributing, partial = set(), set(), {}
    consolidation_reserve = config.get("consolidation_reserve", 32000)
    group_sessions = config.get("distill_group_sessions", 8)
    group_bytes = config.get("distill_group_bytes", 40000)
    pick_counts = Counter(candidate["key"] for candidate in picks)
    inputs = deque()
    for candidate in picks:
        turns = [turn for turn in candidate["turns"] if turn["key"] not in blocked]
        skips["withdrawn-turn"] += len(candidate["turns"]) - len(turns)
        context = candidate["context"]
        context = evidence_turn(context, 8000) if context and context["key"] not in blocked else None
        inputs.append((candidate, {"context": context, "turns": [turn for turn in turns if ready(turn)]}, len(turns)))

    while inputs:
        candidate, session, full_count = inputs.popleft()
        key = candidate["key"]
        if not full_count:
            succeeded.add(key)
            continue
        turns = session["turns"]
        if not turns:
            reasons[key] = "until"
            continue
        topic = candidate["topic"]
        plan = consolidation(files, rules, tombstones, distilled, contexts, notes, known_topics, prepare=model.prepare)
        current_size = model.input_size(model.prepare("consolidate", plan)) or 0
        retain = max(consolidation_reserve, current_size + budget.minimum)
        shared = {"topic": topic, "known_topics": sorted(known_topics)}
        while True:
            payload = {**shared, "context": session["context"], "turns": turns}
            size = model.input_size(model.prepare("distill", payload))
            if len(turns) == 1 or (size is not None and budget.fits(size, retain)):
                break
            turns = turns[:max(1, len(turns) // 2)]
        if size is None:
            summary["oversized_turns"] += 1
            capacity = budget.max_tokens - budget.spent - retain - budget.minimum
            original = turns[0]
            limit = max(2000, min(60000, capacity // 2))
            while True:
                turns = [evidence_turn(original, limit)]
                payload["turns"] = turns
                size = model.input_size(model.prepare("distill", payload))
                if limit == 2000 or (size is not None and budget.fits(size, retain)):
                    break
                limit = max(2000, limit // 2)
        if size is None or not budget.fits(size, retain):
            reasons[key] = "oversize" if size is None else "budget"
            continue

        sessions = [{"context": session["context"], "turns": turns}]
        group = [(candidate, full_count)]
        # Sliced or excerpted turns stay on the single-session path. Duplicate
        # transcripts of one session share a progress key and stay separate too.
        if turns is session["turns"] and len(turns) == full_count and pick_counts[key] == 1:
            while inputs and len(group) < group_sessions:
                following, next_session, next_count = inputs[0]
                if (following["topic"] != topic or pick_counts[following["key"]] != 1
                        or not next_count or len(next_session["turns"]) != next_count):
                    break
                proposed = {**shared, "sessions": sessions + [next_session]}
                prompt = model.prepare("distill", proposed)
                size = model.input_size(prompt)
                if len(prompt.encode()) > group_bytes or size is None or not budget.fits(size, retain):
                    break
                inputs.popleft()
                group.append((following, next_count))
                sessions = proposed["sessions"]
                payload = proposed

        try:
            response = model.ask("distill", payload, retain)
            if response is None:
                reasons.update((member["key"], "budget") for member, _ in group)
                continue
            results = distill_results(response, sessions, topic, known_topics, skips)
        except MemoryError as error:
            failures.append(error)
            reasons.update((member["key"], "model-failure") for member, _ in group)
            continue

        for (member, full_count), session, (new_items, referenced_projects) in zip(group, sessions, results):
            key = member["key"]
            summary["candidates"] += len(new_items)
            new_items = list({item["candidate_id"]: item for item in new_items
                              if item["candidate_id"] not in seen_candidates}.values())
            if new_items:
                new_contexts = dict(contexts)
                if member["repo"] and topic and topic not in contexts:
                    new_contexts[topic] = repo_context(member["repo"], config)
                # Cross-repository decisions need the target repository's context as well.
                for item_topic in sorted(referenced_projects - new_contexts.keys()):
                    new_contexts[item_topic] = repo_context(known_topics[item_topic], config)
                proposed = consolidation(files, rules, tombstones, distilled + new_items, new_contexts, notes,
                                         known_topics, prepare=model.prepare)
                size = model.input_size(model.prepare("consolidate", proposed))
                if size is None or not budget.fits(size):
                    reasons[key] = "oversize" if size is None else "budget"
                    continue
                distilled.extend(new_items)
                seen_candidates.update(item["candidate_id"] for item in new_items)
                contexts = new_contexts
                contributing.add(key)
            succeeded.add(key)
            turns = session["turns"]
            if len(turns) < full_count:
                partial[key] = partial_checkpoint(member, {turn["key"] for turn in turns}, blocked)
                reasons[key] = "until" if not all(map(ready, member["turns"])) else "budget"

    note_acks, candidate_acks, operations = {}, {}, []
    consolidated = False
    if distilled or notes:
        try:
            result = model.ask("consolidate", consolidation(files, rules, tombstones, distilled, contexts, notes,
                                                            known_topics, prepare=model.prepare))
            if result is None:
                reasons.update(dict.fromkeys(contributing, "budget"))
                skips["consolidate-budget"] += 1
                succeeded.difference_update(contributing)
            else:
                operations = result.get("operations")
                if not isinstance(operations, list) or len(operations) > 150:
                    raise MemoryError("consolidate 操作列表无效")
                note_replies = result.get("note_dispositions", [])
                if isinstance(note_replies, list) and len(note_replies) > 150:
                    note_replies = None
                note_ids = {"note:" + name: "note:" + name for name in notes}
                note_acks = acknowledgements(note_replies, operations, note_ids, skips, "invalid-note-disposition")
                candidate_sources = {item["candidate_id"]: item["evidence"]["key"] for item in distilled}
                candidate_acks = acknowledgements(result.get("candidate_dispositions", []), operations,
                                                  candidate_sources, skips, "invalid-candidate-disposition")
                consolidated = True
        except MemoryError as error:
            failures.append(error)
            reasons.update(dict.fromkeys(contributing, "model-failure"))
            skips["consolidate-failure"] += 1
            succeeded.difference_update(contributing)
            operations = []

    for candidate in candidates:
        key = candidate["key"]
        if candidate["turns"] and key not in succeeded:
            remember_pending(pending, candidate, reasons.get(key, "session-limit"))
            summary["deferred"][pending[key]["reason"]] += 1
            continue
        state = partial.get(key, candidate["state"])
        if state["context"]:
            state["context"] = evidence_turn(state["context"], 8000)
        sources[key] = state
        if key in partial:
            remember_pending(pending, candidate, reasons[key])
            summary["deferred"][reasons[key]] += 1
        elif candidate["incomplete"]:
            remember_pending(pending, candidate, "incomplete")
            summary["deferred"]["incomplete"] += 1
        else:
            pending.pop(key, None)
    accepted = set()
    evidence = {row["evidence"]["key"] for row in distilled}
    times = {row["evidence"]["key"]: row["said_at"] for row in distilled if row.get("said_at")}
    scopes = {op["scope"] for op in operations if isinstance(op, dict) and isinstance(op.get("scope"), str)}
    review_repos = {project: repo for repo, project in sorted(aliases.get("keys", {}).items())
                    if f"topic:{project}" in scopes and os.path.isabs(repo) and scrub(repo) == repo
                    and live_repo(repo)[1] == repo}
    repo_heads = {project: oid for project, repo in review_repos.items() if (oid := repo_head(repo))}
    imported_review = None
    if operations and REVIEW_STATE not in files:
        try:
            legacy = initial_state(store, files, aliases)
        except MemoryError:
            # Keep unreadable legacy state available for diagnosis by explicit review.
            repo_heads.clear()
        else:
            if legacy:
                imported_review = files[REVIEW_STATE] = dump(legacy) + "\n"
    counts, details, history = apply_operations(files, operations, evidence, tombstones, {}, today, batch,
                                                 known_topics=known_topics,
                                                 note_operations=note_acks, accepted=accepted, times=times,
                                                 repo_heads=repo_heads)
    if imported_review is not None and files.get(REVIEW_STATE) == imported_review:
        del files[REVIEW_STATE]
    if consolidated:
        settle_candidates(pending_candidates, distilled, candidate_acks, accepted, skips, details)
    if pending_candidates or PENDING_CANDIDATES in before:
        files[PENDING_CANDIDATES] = jsonl(pending_candidates.values())
    summary["pending_candidates"] = len(pending_candidates)
    consumed = sorted(key[5:] for key, index in note_acks.items() if index in accepted)
    if notes:
        skips["note-unconfirmed"] += len(notes) - len(consumed)
    for operation in history:
        if operation["op"] == "skip":
            skips[operation.get("skip_reason", "model-skip")] += 1
    if rule_status.startswith("rules-"):
        skips[rule_status] += len(waiting_notes)
    summary.update(distill_calls=model.calls["distill"], consolidate_calls=model.calls["consolidate"],
                   operations={key: value for key, value in counts.items() if value}, budget_charged=budget.spent)
    summary["consolidate_operations"] = dict(Counter(
        operation["op"] if isinstance(operation, dict) and isinstance(operation.get("op"), str)
        and operation["op"] in counts else "invalid" for operation in operations
    ))
    summary["skips"] = {key: value for key, value in skips.items() if value}
    summary["pending"] = len(pending)
    if pending:
        summary["oldest_pending"] = datetime.fromtimestamp(min(p["first"] for p in pending.values())).isoformat()
    set_state(files, sources, pending, aliases)
    if (files == before and not consumed and not history and not summary["deferred"] and not summary["skips"]
            and not summary["oversized_turns"] and not failures):
        if dry:
            show_diff(before, files)
        return

    if failures:
        details.extend(("deferred", str(error)) for error in failures)
    if stats["corrupt_records"]:
        details.append(("diagnostic", f"跳过 {stats['corrupt_records']} 条已结束的损坏记录并重新同步回合"))
    append_report(files, today, {**counts, "revert": 0}, details, summary)
    files[".state/runs.jsonl"] = files.get(".state/runs.jsonl", "") + jsonl([
        {"id": batch, "time": now.isoformat(), "marker": MARKER, "model_sessions": sorted(model.sessions)}
    ])
    processed, latest = set(), None
    for candidate in candidates:
        if candidate["key"] in succeeded:
            done = set(sources[candidate["key"]]["seen"]).intersection(turn["key"] for turn in candidate["turns"])
            processed.update(done)
            latest = max([latest or 0] + [turn["time"] for turn in candidate["turns"]
                                          if turn["key"] in done and turn["time"] is not None]) or None
    files[f".state/batches/{batch}.json"] = dump({
        "sources": sorted(processed), "sessions": sorted(succeeded), "operations": history, "notes": consumed,
        "counts": counts, "time": now.isoformat(),
    }) + "\n"
    if dry:
        validate_files(files)
        if not failures or any(counts.values()):
            show_diff(before, files)
    else:
        # Author date: the newest conversation this batch covers; commit date stays the publish time.
        store.commit(files, batch, head, authored=latest)
        print("published " + dump({"batch": batch, "counts": counts, "pending": len(pending)}))
    if failures:
        raise failures[0]
