"""Regression tests for consolidation and scoped memory search."""
import json
import subprocess
from unittest import TestCase

from test_memory import Fixture, NOW, claude_rows, model_op, write_rows
from collect import project_slug
from common import MemoryError, dump, jsonl
from pipeline import HINT_BYTES, MODEL_INPUT_BYTES, consolidation, identifier, inferred_candidates, prepare_prompt
from publish import apply_operations, read_rows, read_sources, render_entry, validate_candidate_body
from sessions import user_kind


CONSOLIDATE_STUB = """
import json, sys
prompt = sys.stdin.read()
data = json.loads(prompt.splitlines()[-1])
if "turns" in data:
    print(json.dumps({"candidates": [{"type": "user", "scope": "global", "claim": "Prefer brief reviews.",
                      "evidence": {"key": data["turns"][0]["key"], "quote": "Prefer"}}]}))
else:
    candidate, = data["candidates"]
    print(json.dumps({"operations": []}))
"""


class Consolidation(Fixture):
    def test_consolidation_budget_fits_new_candidates(self):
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
        stub = CONSOLIDATE_STUB.replace(
            '    candidate, = data["candidates"]',
            f'    assert {MODEL_INPUT_BYTES - 1600} <= len(prompt.encode()) <= {MODEL_INPUT_BYTES}\n'
            '    assert data["global_rules"].startswith("规则 ")\n'
            '    candidate, = data["candidates"]')
        (self.root / "model-stub.py").write_text(stub)
        write_rows(self.claude, claude_rows())
        first = json.loads(self.cli("run").stdout.splitlines()[-1].removeprefix("summary "))
        self.assertEqual(first["consolidate_calls"], 1)
        self.assertEqual(first["pending"], 0)
        files = self.store.snapshot()
        self.assertEqual(len(read_sources(files)[0]["seen"]), 1)
        self.assertNotIn(".state/pending-candidates.jsonl", files)
        second = json.loads(self.cli("run").stdout.splitlines()[-1].removeprefix("summary "))
        self.assertEqual(second["distill_calls"], 0)
        self.assertEqual(second["consolidate_calls"], 0)

    def test_invalid_consolidation_keeps_session_and_note_pending(self):
        write_rows(self.claude, claude_rows())
        note = self.cli("note", "Prefer a short review.").stdout.strip()
        stub = self.root / "model-stub.py"
        stub.write_text(CONSOLIDATE_STUB.replace('print(json.dumps({"operations": []}))', 'print("invalid JSON")'))
        failed = self.cli("run", check=False)
        self.assertNotEqual(failed.returncode, 0)
        summary = json.loads(failed.stdout.splitlines()[-1].removeprefix("summary "))
        self.assertEqual(summary["skips"]["consolidate-failure"], 1)
        files = self.store.snapshot()
        self.assertEqual(read_sources(files), [])
        self.assertEqual(read_rows(files, ".state/pending.jsonl")[0]["key"], "claude:session-one")
        self.assertIn(note, dict(self.store.notes()))
        self.assertNotIn(".state/pending-candidates.jsonl", files)

        stub.write_text(CONSOLIDATE_STUB)
        self.cli("run")
        files = self.store.snapshot()
        self.assertEqual(len(read_sources(files)[0]["seen"]), 1)
        self.assertEqual(read_rows(files, ".state/pending.jsonl"), [])
        self.assertIn(note, dict(self.store.notes()))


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
    def test_find_ranks_words_and_reads_fixed_head_without_modifying_store(self):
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
        counts, _, _ = apply_operations(files, fields, {"claude:fixture:1"}, [], "2025-01-02", batch,
                                         known_topics={topic, "other"})
        self.assertEqual(counts["add"], len(fields))
        files[".state/aliases.json"] = dump({"topics": {"former-project": topic}})
        files[f".state/batches/{batch}.json"] = dump({"notes": []})
        self.store.commit(files, batch, "")
        entry_path = self.store.root / f"projects/{topic}/flight-manual.md"
        entry_path.write_text("Uncommitted entry")
        head = self.store.head()
        lines = self.cli("find", "Schedule FALCON").stdout.splitlines()
        self.assertEqual([line.split("\t")[0] for line in lines],
                         ["Falcon schedule", "Falcon launch", "Falcon guide", "Timing", "Flight manual"])
        self.assertIn("2025-01-02\tSchedule\t", lines[4])
        self.assertTrue(lines[4].endswith(str(self.store.root / f"projects/{topic}/flight-manual.md")))
        scoped = self.cli("find", "--topic", topic, "falcon", "schedule").stdout
        self.assertEqual([line.split("\t")[0] for line in scoped.splitlines()], ["Falcon guide", "Flight manual"])
        self.assertEqual(self.cli("find", "--topic", "former-project", "falcon", "schedule").stdout, scoped)
        by_here = self.cli("find", "--here", "falcon").stdout
        self.assertTrue(by_here.startswith("Falcon guide\t"))
        self.assertIn("Falcon launch", by_here)
        self.assertNotIn("Timing", by_here)
        self.assertEqual(self.cli("find", "--global", "falcon").stdout.split("\t")[0], "Falcon launch")
        combined = self.cli("find", "--topic", topic, "--global", "falcon").stdout
        self.assertEqual([line.split("\t")[0] for line in combined.splitlines()], ["Falcon launch", "Falcon guide"])
        self.assertEqual(self.store.head(), head)
        self.assertEqual(entry_path.read_text(), "Uncommitted entry")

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
