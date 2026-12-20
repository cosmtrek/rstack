"""Regression tests for candidate retries and scoped memory search."""
import json
import subprocess
from unittest import TestCase

from test_memory import Fixture, NOW, claude_rows, model_op, write_rows
from collect import project_slug
from common import MemoryError, dump, jsonl
from pipeline import HINT_BYTES, MODEL_INPUT_BYTES, consolidation, identifier, inferred_candidates, prepare_prompt
from publish import (PENDING_CANDIDATES, apply_operations, read_rows, render_entry, validate_candidate_body,
                     validate_files, validate_pending_candidate)
from sessions import user_kind


RETRY_STUB = """
import json, sys
data = json.loads(sys.stdin.read().splitlines()[-1])
if "turns" in data:
    key = data["turns"][0]["key"]
    items = [{"type": "user", "scope": "global", "claim": label,
              "evidence": {"key": key, "quote": "Prefer short reviews."}}
             for label in ("First decision", "Second decision", "Third decision", "Fourth decision",
                           "Fifth decision")]
    print(json.dumps({"candidates": items + items[:1]}))
else:
    items = data["candidates"]
    first = "quote" in items[0]["evidence"]
    if first:
        assert len(items) == 5 and len({item["candidate_id"] for item in items}) == 5, items
        for item in items:
            assert item["candidate_id"].startswith("cand:") and len(item["candidate_id"]) == 21, item
        good = {"op": "add", "sources": [items[0]["evidence"]["key"]], "scope": "global",
                "name": "Review format", "description": "When reviewing", "type": "user", "claim": "Keep it brief."}
        bad = dict(good, scope="topic:unknown")
        replies = [{"id": items[i]["candidate_id"], "disposition": "add", "operation": index}
                   for i, index in ((0, 0), (1, 1), (3, True), (4, 0))]
        print(json.dumps({"operations": [good, bad], "candidate_dispositions": replies}))
    else:
        assert [item["claim"] for item in items] == ["Second decision", "Third decision", "Fourth decision"], items
        assert all(set(item["evidence"]) == {"key"} for item in items), items
        print(json.dumps({"operations": [{"op": "skip", "reason": "Already handled."}],
                          "candidate_dispositions": [{"id": item["candidate_id"], "disposition": "skip", "operation": 0}
                                                      for item in items]}))
"""

PUBLISH_RETRY_STUB = """
import json, sys
prompt = sys.stdin.read()
data = json.loads(prompt.splitlines()[-1])
if "turns" in data:
    print(json.dumps({"candidates": [{"type": "user", "scope": "global", "claim": "Prefer brief reviews.",
                      "evidence": {"key": data["turns"][0]["key"], "quote": "Prefer"}}]}))
else:
    candidate, = data["candidates"]
    if "quote" in candidate["evidence"]:
        print(json.dumps({"operations": [], "candidate_dispositions": []}))
    else:
        op = {"op": "add", "type": "user", "scope": "global", "name": "Brief review",
              "description": "When reviewing", "claim": candidate["claim"], "sources": [candidate["evidence"]["key"]]}
        print(json.dumps({"operations": [op], "candidate_dispositions": [
            {"id": candidate["candidate_id"], "disposition": "add", "operation": 0}]}))
"""


class CandidateRetries(Fixture):
    def stage_retry(self, message="Prefer short reviews.", stub=PUBLISH_RETRY_STUB):
        write_rows(self.claude, claude_rows(message))
        (self.root / "model-stub.py").write_text(stub)
        result = self.cli("run")
        return json.loads(result.stdout.splitlines()[-1].removeprefix("summary "))

    def test_consolidation_budget_fits_new_and_pending_candidates(self):
        files, batch, head = self.batch()
        files[".state/tombstones.jsonl"] = jsonl(
            {"claim": "Brief reviews. " * 50, "scope": "global", "source_key": f"old:{index}"}
            for index in range(10))
        self.store.commit(files, batch, head)
        rules = self.root / "rules.md"
        overhead = len(prepare_prompt("consolidate", {}).encode()) + HINT_BYTES
        rules.write_text("规则 " * ((MODEL_INPUT_BYTES - overhead - 1300) // len("规则 ".encode())))
        self.config.update(global_rules=str(rules), rules_bytes=MODEL_INPUT_BYTES)
        (self.home / "config" / "agent-memory.json").write_text(dump(self.config))
        stub = PUBLISH_RETRY_STUB.replace(
            '    candidate, = data["candidates"]',
            f'    assert {MODEL_INPUT_BYTES - 1600} <= len(prompt.encode()) <= {MODEL_INPUT_BYTES}\n'
            '    assert data["global_rules"].startswith("规则 ")\n'
            '    candidate, = data["candidates"]')
        first = self.stage_retry(stub=stub)
        self.assertEqual(first["consolidate_calls"], 1)
        self.assertEqual(first["pending_candidates"], 1)
        second = json.loads(self.cli("run").stdout.splitlines()[-1].removeprefix("summary "))
        self.assertEqual(second["distill_calls"], 0)
        self.assertEqual(second["consolidate_calls"], 1)
        self.assertEqual(second["pending_candidates"], 0)
        self.assertIn("global/brief-review.md", self.store.snapshot())

    def test_rescan_preserves_session_published_by_later_retry(self):
        self.assertEqual(self.stage_retry()["pending_candidates"], 1)
        files = self.store.snapshot()
        target = next(name for name in files if name.startswith(".state/batches/"))
        target = target.removeprefix(".state/batches/").removesuffix(".json")
        sources = read_rows(files, ".state/sources.jsonl")
        self.assertTrue(sources)
        self.cli("run")
        head = self.store.head()
        self.assertIn("global/brief-review.md", self.store.snapshot())
        self.assertEqual(self.cli("rescan", target).stdout.strip(), "rescan 0")
        self.assertEqual(self.store.head(), head)
        self.assertEqual(read_rows(self.store.snapshot(), ".state/sources.jsonl"), sources)

    def test_pending_queue_rejects_oversize_body_and_discards_copy_of_saved_message(self):
        message = "Prefer concise reviews. " * 25 + "Use headings."
        self.assertEqual(self.stage_retry(message)["pending_candidates"], 1)
        files = self.store.snapshot()
        row, = read_rows(files, PENDING_CANDIDATES)
        row["candidate"]["how"] = "界" * 2731
        files[PENDING_CANDIDATES] = jsonl([row])
        with self.assertRaisesRegex(MemoryError, "候选正文超过"):
            validate_files(files)
        row["candidate"]["how"] = message
        files[PENDING_CANDIDATES] = jsonl([row])
        batch = identifier(NOW)
        files[f".state/batches/{batch}.json"] = dump({"notes": []})
        self.store.commit(files, batch, self.store.head())
        (self.root / "model-stub.py").write_text("raise AssertionError('unexpected call')")
        summary = json.loads(self.cli("run").stdout.splitlines()[-1].removeprefix("summary "))
        self.assertEqual(summary["skips"]["invalid-pending-candidate"], 1)
        self.assertEqual(summary["consolidate_calls"], 0)
        self.assertEqual(read_rows(self.store.snapshot(), PENDING_CANDIDATES), [])

    def first_run(self):
        write_rows(self.claude, claude_rows())
        (self.root / "model-stub.py").write_text(RETRY_STUB)
        result = self.cli("run")
        summary = json.loads(result.stdout.splitlines()[-1].removeprefix("summary "))
        self.assertEqual(summary["skips"]["invalid-candidate-disposition"], 1)
        self.assertEqual(summary["skips"]["invalid-operation"], 1)
        self.assertEqual(summary["pending_candidates"], 3)
        files = self.store.snapshot()
        self.assertIn("global/review-format.md", files)
        self.assertNotIn("Prefer short reviews.", files[PENDING_CANDIDATES])
        self.assertEqual([row["retries"] for row in read_rows(files, PENDING_CANDIDATES)], [0, 0, 0])

    def test_partial_session_retries_only_unresolved_candidates(self):
        self.first_run()
        head = self.store.head()
        self.cli("run", "--dry-run")
        self.assertEqual(self.store.head(), head)
        self.assertEqual(len(read_rows(self.store.snapshot(), PENDING_CANDIDATES)), 3)
        result = self.cli("run")
        summary = json.loads(result.stdout.splitlines()[-1].removeprefix("summary "))
        self.assertEqual(summary["distill_calls"], 0)
        self.assertEqual(summary["pending_candidates"], 0)
        self.assertEqual(read_rows(self.store.snapshot(), PENDING_CANDIDATES), [])

    def test_pending_candidates_stop_after_three_retries(self):
        self.first_run()
        (self.root / "model-stub.py").write_text(
            'import sys\nsys.stdin.read()\nprint(\'{"operations": [], "candidate_dispositions": []}\')\n')
        for expected in (1, 2):
            self.cli("run")
            self.assertEqual([row["retries"] for row in read_rows(self.store.snapshot(), PENDING_CANDIDATES)],
                             [expected] * 3)
        self.cli("run")
        files = self.store.snapshot()
        self.assertEqual(read_rows(files, PENDING_CANDIDATES), [])
        self.assertTrue(any("candidate retry limit reached" in text for name, text in files.items()
                            if name.startswith("log/")))

    def test_withdrawn_pending_candidates_are_discarded_before_calling_model(self):
        self.first_run()
        self.cli("revert", "global/review-format.md")
        (self.root / "model-stub.py").write_text("raise AssertionError('unexpected call')")
        result = self.cli("run")
        summary = json.loads(result.stdout.splitlines()[-1].removeprefix("summary "))
        self.assertEqual(summary["consolidate_calls"], 0)
        self.assertEqual(read_rows(self.store.snapshot(), PENDING_CANDIDATES), [])


class CandidateBody(TestCase):
    def test_distill_rejects_long_verbatim_body_fields_and_keeps_short_confirmation(self):
        message = "Prefer concise reviews. " * 25 + "Use headings."
        turn = {"key": "claude:fixture:1", "offset": 1, "user": message}
        candidate = {"type": "user", "scope": "global", "claim": "Prefer brief reviews.",
                     "evidence": {"key": turn["key"], "quote": "Prefer"}}
        for field in ("claim", "why", "how"):
            with self.subTest(field=field), self.assertRaisesRegex(MemoryError, "照抄"):
                inferred_candidates({"candidates": [{**candidate, field: "Summary: " + message}]}, [turn], None)
        with self.assertRaisesRegex(MemoryError, "照抄"):
            inferred_candidates({"candidates": [dict(candidate, claim=message[:450])]}, [turn], None)
        with self.assertRaisesRegex(MemoryError, "候选正文超过"):
            inferred_candidates({"candidates": [dict(candidate, how="界" * 2731)]}, [turn], None)
        turn["user"] = "Prefer brief reviews."
        candidate["evidence"]["confirmed_statement"] = turn["user"]
        result = inferred_candidates({"candidates": [candidate]}, [turn], {"answer": turn["user"]})
        self.assertEqual(result[0]["claim"], turn["user"])


class SearchAndContext(Fixture):
    def test_find_ranks_words_and_reads_review_state_without_modifying_store(self):
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True)
        topic = project_slug(self.root.name)
        files = {}
        batch = identifier(NOW)
        fields = [
            dict(model_op(), name="Falcon launch", description="Schedule", claim="A plan."),
            dict(model_op(), name="Falcon guide", description="Schedule", scope=f"topic:{topic}", claim="A plan."),
            dict(model_op(), name="Flight manual", description="Schedule", scope=f"topic:{topic}", claim="A plan."),
            dict(model_op(), name="Timing", description="Schedule", scope="topic:other", claim="Falcon details."),
            dict(model_op(), name="Falcon schedule", description="Basics", scope="topic:other", claim="A plan."),
        ]
        counts, _, _ = apply_operations(files, fields, {"claude:fixture:1"}, [], {}, "2025-01-02", batch,
                                         known_topics={topic, "other"})
        self.assertEqual(counts["add"], len(fields))
        files[f".state/batches/{batch}.json"] = dump({"notes": []})
        self.store.commit(files, batch, "")
        review_path = self.store.root / ".state" / "review-state.json"
        review = dump({"entries": {f"projects/{topic}/flight-manual.md": {
            "aliases": ["Falcon"], "status": "needs-verify",
        }}})
        review_path.write_text(review)
        head = self.store.head()
        lines = self.cli("find", "Schedule FALCON").stdout.splitlines()
        self.assertEqual([line.split("\t")[0] for line in lines],
                         ["Falcon schedule", "Falcon launch", "Falcon guide", "Flight manual", "Timing"])
        self.assertIn("2025-01-02 [待核实]\tSchedule\t", lines[3])
        self.assertTrue(lines[3].endswith(str(self.store.root / f"projects/{topic}/flight-manual.md")))
        scoped = self.cli("find", "--topic", topic, "falcon", "schedule").stdout
        self.assertEqual([line.split("\t")[0] for line in scoped.splitlines()], ["Falcon guide", "Flight manual"])
        by_here = self.cli("find", "--here", "falcon").stdout
        self.assertTrue(by_here.startswith("Falcon guide\t"))
        self.assertIn("Falcon launch", by_here)
        self.assertNotIn("Timing", by_here)
        self.assertEqual(self.cli("find", "--global", "falcon").stdout.split("\t")[0], "Falcon launch")
        combined = self.cli("find", "--topic", topic, "--global", "falcon").stdout
        self.assertEqual(len(combined.splitlines()), 3)
        self.assertEqual(self.store.head(), head)
        self.assertEqual(review_path.read_text(), review)

    def test_consolidation_keeps_relevant_bodies_as_projects_grow(self):
        fields = {"name": "Old decision", "description": "When planning", "confirmed": "2025-01-02",
                  "type": "user", "sources": ["claude:fixture:1"]}
        files = {f"projects/demo/noise-{i}.md": render_entry(fields, "Unrelated.") for i in range(24)}
        files.update({f"projects/demo/match-{i}.md": render_entry(fields, "Nebula logistics.") for i in range(13)})
        # A relevant entry in another project must also beat same-project entries with zero overlap.
        target = "projects/other/related.md"
        files[target] = render_entry(fields, "Background. " * 85 + "Nebula logistics.")
        candidate = {"scope": "topic:demo", "claim": "Nebula logistics", "evidence": {"key": "claude:fixture:1"}}
        selected = consolidation(files, "", [], [candidate], {}, {}, {"demo", "other"})["topics"]
        self.assertEqual(len(selected), 24)
        self.assertIn("Nebula logistics.", selected[target]["body"])
        self.assertTrue(all(f"projects/demo/match-{i}.md" in selected for i in range(13)))

    def test_dream_command_is_filtered(self):
        self.assertEqual(user_kind("<command-name>/dream</command-name>\nDream request", ()), "")
        self.assertEqual(user_kind("Consider a dream journal.", ()), "user")

    def test_wrapped_long_excerpt_copy_is_rejected(self):
        original = " ".join(f"segment-{i:03d}" for i in range(90))
        wrapped = "User requested: " + original[:500] + " (summary)"
        with self.assertRaises(MemoryError):
            validate_candidate_body({"claim": wrapped}, original)
        validate_candidate_body({"claim": "User prefers concise status updates."}, original)

    def test_malformed_pending_candidate_is_skipped_without_crashing(self):
        valid_id = "cand:" + "a" * 16
        valid = {"candidate": {"candidate_id": valid_id, "type": "user", "scope": "global",
                               "claim": "Prefer brief notes.", "evidence": {"key": "claude:s1:k1"},
                               "topic": "", "said_at": None}, "retries": 0}
        broken = {"candidate": {"type": "user", "scope": "global",
                                "claim": "Missing candidate_id.", "evidence": {"key": "claude:s1:k2"},
                                "topic": ""}, "retries": 0}
        with self.assertRaises(MemoryError):
            validate_pending_candidate(broken)
        validate_pending_candidate(valid)

    def test_pending_candidate_dropped_when_source_gains_no_memory_marker(self):
        repo = self.root / "guarded-repo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        rows = claude_rows("Prefer concise alerts.", sid="guarded-session")
        rows[0]["cwd"] = str(repo)
        write_rows(self.claude, rows)
        seen_calls = self.root / "consolidate-calls.jsonl"
        (self.root / "model-stub.py").write_text(f"""import json, pathlib, sys
data = json.loads(sys.stdin.read().splitlines()[-1])
if "turns" in data:
    t = data["turns"][0]
    print(json.dumps({{"candidates": [{{"type": "user", "scope": "global", "claim": "Prefer concise alerts.",
        "evidence": {{"key": t["key"], "quote": "Prefer concise alerts"}}}}]}}))
else:
    with pathlib.Path({str(seen_calls)!r}).open("a") as handle:
        handle.write(json.dumps(data["candidates"]) + "\\n")
    # Omit candidate_dispositions so the candidate enters pending-candidates.
    print(json.dumps({{"operations": [], "candidate_dispositions": []}}))
""")
        self.cli("run")
        self.assertEqual(len(read_rows(self.store.snapshot(), ".state/pending-candidates.jsonl")), 1)
        (repo / ".no-memory").write_text("")
        result = self.cli("run")
        summary = json.loads(result.stdout.splitlines()[-1].removeprefix("summary "))
        self.assertEqual(summary["skips"].get("excluded-pending-candidate"), 1)
        self.assertEqual(len(read_rows(self.store.snapshot(), ".state/pending-candidates.jsonl")), 0)
        self.assertEqual(len(seen_calls.read_text().splitlines()), 1)
