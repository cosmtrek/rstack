"""Regressions for the second review and the live topic index finding."""
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from test_memory import Fixture, NOW, SCRIPTS, STUB, claude_rows, codex_event, codex_message, model_op, write_rows

from collect import collect
from common import MemoryError, dump, jsonl
from pipeline import identifier, inferred_candidates
from publish import apply_operations, read_rows, read_sources, set_state, validate_files


class SecondReview(Fixture):
    def configure(self, **values):
        self.config.update(values)
        (self.home / "config/agent-memory.json").write_text(dump(self.config))

    def test_R3_each_user_message_has_evidence_in_same_completed_turn(self):
        rollout = Path(self.config["codex_dir"]) / "sessions/rollout-steered.jsonl"
        users = [codex_message("user", "Prefer concise reviews."),
                 codex_message("user", "Prefer headings for findings.")]
        for index, user in enumerate(users):
            user["payload"]["id"] = f"steer-{index}"
        write_rows(rollout, [
            {"type":"session_meta","payload":{"id":"steered","source":"cli"}},
            codex_event("task_started"), users[0],
            {"type":"response_item","payload":{"type":"function_call","name":"read"}},
            users[1], codex_message("assistant", "Acknowledged both.", "final_answer"),
            codex_event("task_complete"),
        ])
        self.cli("run")
        files = self.store.snapshot()
        row = next(iter(read_sources(files)))
        self.assertEqual(row["offset"], rollout.stat().st_size)
        keys = set(row["seen"])
        self.assertEqual(len(keys), 2)
        manifest = next(json.loads(value) for name, value in files.items() if name.startswith(".state/batches/"))
        self.assertEqual(set(manifest["sources"]), keys)
        self.assertEqual(set(json.loads(files["global/review-format.md"].split("\nsources: ", 1)[1].splitlines()[0])), keys)
        head = self.store.head()
        self.cli("run")
        self.assertEqual(self.store.head(), head)

    def test_R3_partial_evidence_cannot_advance_past_unsent_message(self):
        rollout = Path(self.config["codex_dir"]) / "sessions/rollout-budget.jsonl"
        users = [codex_message("user", f"Prefer constraint {i}. " + "Review evidence. " * 4100)
                 for i in range(2)]
        for index, user in enumerate(users):
            user["payload"]["id"] = f"budget-{index}"
        write_rows(rollout, [{"type":"session_meta","payload":{"id":"budget","source":"cli"}},
                             codex_event("task_started"), *users,
                             codex_message("assistant","Both noted.","final_answer"), codex_event("task_complete")])
        self.cli("run")
        first = read_sources(self.store.snapshot())[0]
        self.assertEqual(first["offset"], 0)
        self.assertEqual(len(first["seen"]), 1)
        self.cli("run")
        second = read_sources(self.store.snapshot())[0]
        self.assertEqual(second["offset"], rollout.stat().st_size)
        self.assertEqual(len(second["seen"]), 2)
        self.assertLess(set(first["seen"]), set(second["seen"]))

    def test_R3_confirmation_cannot_cite_final_answer_from_same_turn(self):
        reply = "Use the short format."
        turns = [{"key":"first", "user":"Discuss review formats.", "answer":reply, "offset":100},
                 {"key":"second", "user":"Yes.", "answer":reply, "offset":100}]
        candidate = {"type":"user","scope":"global","claim":reply,"why":"Keeps reviews readable.",
                     "evidence":{"key":"second","quote":"Yes.","confirmed_statement":reply}}
        with self.assertRaises(MemoryError):
            inferred_candidates({"candidates":[candidate]}, turns, None)
        self.assertEqual(inferred_candidates({"candidates":[candidate]}, turns,
                                             {"answer":reply}), [candidate])

    def test_R4_active_retry_keeps_original_scan_window(self):
        historical = claude_rows("Prefer old preferences.")
        for item in historical:
            item["timestamp"] = (NOW - timedelta(days=30)).isoformat()
        current = claude_rows("Prefer recent preferences.")
        current[0]["uuid"] = "current"
        write_rows(self.claude, historical + current)
        first, window = NOW.timestamp(), (NOW - timedelta(days=1)).timestamp()
        os.utime(self.claude, (first, first))
        with patch.dict(os.environ, self.env):
            _, _, pending = collect({**self.config, "quiet_seconds":3600}, {}, {}, {}, window, first, [])
            # On the retry the old (initially eligible) recent turn is also before the new window.
            _, candidates, _ = collect({**self.config, "quiet_seconds":3600}, {}, pending, {},
                                       first + 60, first + 7200, [])
        self.assertEqual([t["user"] for t in candidates[0]["turns"]], ["Prefer recent preferences."])
        self.assertEqual(next(iter(pending.values()))["since"], window)

    def test_R5_omitted_old_note_does_not_starve_new_note(self):
        self.configure(max_notes=1)
        first = self.cli("note", "Always omit this note.").stdout.strip()
        second = self.cli("note", "Process this later note.").stdout.strip()
        # Pin ordering without relying on the random component within a single second.
        first, second = sorted((first, second))
        (self.store.root / "inbox" / first).write_text("Always omit this note.\n")
        (self.store.root / "inbox" / second).write_text("Process this later note.\n")
        stub = STUB.replace('    sources =', '''    if any("Always omit" in item for item in data["notes"].values()):
        print(json.dumps({"operations": [], "note_dispositions": []}))
        sys.exit(0)
    sources =''')
        (self.root / "model-stub.py").write_text(stub)
        self.cli("run")
        self.assertEqual(set(dict(self.store.notes())), {first, second})
        self.cli("run")
        self.assertEqual(set(dict(self.store.notes())), {first})

    def test_R6_structurally_corrupt_record_resynchronizes_and_batch_continues(self):
        file = Path(self.config["codex_dir"]) / "sessions/rollout-corrupt.jsonl"
        write_rows(file, [{"type":"session_meta","payload":{"id":"corrupt","source":"cli"}},
                         codex_event("task_started"), codex_message("user", "Ignore interrupted input."),
                         {"type":"response_item","payload":"bad"},
                         codex_message("assistant", "Orphan response.", "final_answer"),
                         codex_event("task_complete"), codex_event("task_started"),
                         codex_message("user", "Prefer valid later input."),
                         codex_message("assistant", "Completed.", "final_answer"), codex_event("task_complete")])
        write_rows(self.claude, claude_rows())
        output = self.cli("run")
        files = self.store.snapshot()
        rows = {row["id"]: row for row in read_sources(files)}
        self.assertEqual(rows["corrupt"]["context"]["user"], "Prefer valid later input.")
        self.assertEqual(len(rows["corrupt"]["seen"]), 1)
        self.assertIn("session-one", rows)
        self.assertIn('"corrupt_records": 1', output.stdout)

    def test_R7_aggregate_watermarks_over_file_limit_publish_with_new_work(self):
        # Whitespace makes the size large without synthetic credentials or arbitrary filler keys.
        answer = "\u3000" * (1024 * 1024 // 3 + 1)
        saved = {f"codex:historic-{index}": {
            "source":"codex", "id":f"historic-{index}", "path":f"/fixture/history/{index}.jsonl",
            "seen":[f"codex:historic-{index}:old"], "offset":123,
            "context":{"user":"Historical request.", "answer":answer}
        } for index in range(17)}
        self.assertGreater(len(saved) * len(answer.encode()), 16 * 1024 * 1024)
        files = {"MEMORY.md":"# Global memory\n\n"}
        set_state(files, saved, {}, {})
        manifest = identifier(NOW)
        files[f".state/batches/{manifest}.json"] = dump({"notes":[]})
        self.store.commit(files, manifest, "")
        note = self.cli("note", "Prefer a short review.").stdout.strip()
        write_rows(self.claude, claude_rows())
        self.cli("run")
        updated = self.store.snapshot()
        rows = {row["source"] + ":" + row["id"]:row for row in read_sources(updated)}
        self.assertIn("claude:session-one", rows)
        self.assertEqual({key: rows[key] for key in saved}, saved)
        self.assertNotIn(note, dict(self.store.notes()))
        self.assertIn("global/review-format.md", updated)

    def test_R7_legacy_state_migrates_on_next_publish(self):
        row = {"source":"codex", "id":"historic", "path":"/fixture/archive.jsonl",
               "seen":["codex:historic:old"], "offset":123}
        shard_row = dict(row, id="sharded", offset=456, seen=["codex:sharded:one", "codex:sharded:two"])
        overlap = dict(shard_row, offset=23, seen=["codex:sharded:old", "codex:sharded:one"])
        combined = dict(shard_row, seen=["codex:sharded:old", *shard_row["seen"]])
        batch = identifier(NOW)
        files = {".state/directions.json": '{ "demo": "Static project description." }\n'}
        op = dict(model_op(), type="project", scope="topic:demo", direction="Ignored model description")
        apply_operations(files, [op], {"claude:fixture:1"}, [],
                         NOW.date().isoformat(), batch, known_topics={"demo"})
        set_state(files, {"codex:sharded": shard_row}, {}, {"topics": {"demo": "renamed-demo"}})
        retired = {
            ".state/review-state.json": dump({"entries": {}}) + "\n",
            ".state/sources.jsonl": jsonl([row, overlap]),
            ".state/pending-candidates.jsonl": dump({"candidate": {}, "retries": 0}) + "\n",
            "retro-candidates/2025-01-02.md": "# Historical retro candidates\n",
        }
        files.update(retired)
        files[f".state/batches/{batch}.json"] = dump({"notes": [], "kind": "review", "reports": []})
        revision = self.legacy_commit(files, batch)
        self.assertEqual(self.store.snapshot(revision), files)
        self.assertCountEqual(read_sources(files), [row, combined])
        for name, content in retired.items():
            with self.subTest(name=name), self.assertRaisesRegex(MemoryError, "发布路径无效"):
                validate_files({"MEMORY.md": "# Global memory\n\n", name: content})
        self.store.recover()
        for name, content in retired.items():
            self.assertEqual((self.store.root / name).read_text(), content)
        write_rows(self.claude, claude_rows())
        self.cli("run")
        updated = self.store.snapshot()
        for name in retired:
            self.assertNotIn(name, updated)
            self.assertFalse((self.store.root / name).exists())
        for watermark in (row, combined):
            self.assertIn(watermark, read_sources(updated))
        for name in (".state/directions.json", "projects/demo/MEMORY.md"):
            self.assertEqual(updated[name], files[name])
        self.assertEqual(updated["projects/demo/review-format.md"], files["projects/demo/review-format.md"])
        self.assertNotIn("projects/renamed-demo/MEMORY.md", updated)
        self.assertIn("Static project description.", updated["MEMORY.md"])
        self.assertEqual(updated[f".state/batches/{batch}.json"], files[f".state/batches/{batch}.json"])
        for commit in self.store.git("rev-list", "HEAD").splitlines():
            snapshot = self.store.snapshot(commit)
            validate_files(snapshot, historical=True)

    def test_revert_entry_on_legacy_head_retires_review_state(self):
        files, batch, _ = self.batch()
        files[".state/review-state.json"] = dump({"entries": {}})
        files[".state/pending-candidates.jsonl"] = "{}\n"
        revision = self.legacy_commit(files, batch)

        self.cli("revert", "review-format")
        updated = self.store.snapshot()
        self.assertNotIn("global/review-format.md", updated)
        self.assertNotIn(".state/review-state.json", updated)
        self.assertNotIn(".state/pending-candidates.jsonl", updated)
        self.assertTrue(read_rows(updated, ".state/tombstones.jsonl"))
        self.assertEqual(self.store.snapshot(revision), files)
        validate_files(updated)

    def test_R8_first_note_alone_loads_validated_repository_context(self):
        repo = self.root / "fixture-repository"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        (repo / "AGENTS.md").write_text("Use a separate review document.\n")
        stub = STUB.replace("    sources =", '''    assert data["candidates"] == []
    topic, context = next(iter(data["contexts"].items()))
    assert "Use a separate review document." in context["repository_docs"]["AGENTS.md"]
    assert all("Repository locator:" not in note for note in data["notes"].values())
    sources =''')
        (self.root / "model-stub.py").write_text(stub)
        note = subprocess.run([sys.executable,"-I",str(SCRIPTS/"rstack-memory"),"note","Prefer local review."],
                              cwd=repo,env=self.env,capture_output=True,text=True,check=True).stdout.strip()
        self.cli("run")
        self.assertNotIn(note, dict(self.store.notes()))
        self.assertIn("global/review-format.md", self.store.snapshot())

    def test_cross_repository_claim_loads_that_repository(self):
        # A decision about repo B made in repo A must be checked against B's commits.
        current = self.root / "current-repo"
        current.mkdir()
        subprocess.run(["git", "-C", str(current), "init", "-q"], check=True)
        repo = self.root / "otherrepo"
        repo.mkdir()
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "feat: ship review stage"], check=True)
        self.configure(known_repos=[str(repo)])
        marker = self.root / "consolidate-checked"
        (self.root / "model-stub.py").write_text(f"""import json, pathlib, sys
data = json.loads(sys.stdin.read().splitlines()[-1])
if "turns" in data:
    assert data["known_topics"] == ["current-repo", "otherrepo"], data["known_topics"]
    assert data["topic"] == "current-repo"
    turn = data["turns"][0]
    print(json.dumps({{"candidates": [{{"type": "project", "scope": "topic:otherrepo",
        "claim": "Plan a review stage.", "why": "Second opinion.",
        "evidence": {{"key": turn["key"], "quote": "Prefer"}}}}]}}))
else:
    key = "otherrepo"
    context = data["contexts"][key]
    assert "ship review stage" in context["recent_commits"]
    assert data["candidates"][0]["scope"] == "topic:" + key
    pathlib.Path({str(marker)!r}).touch()
    print(json.dumps({{"operations": [{{"op": "skip", "reason": "already shipped"}}], "note_dispositions": []}}))
""")
        rows = claude_rows()
        rows[0]["cwd"] = str(current)
        write_rows(self.claude, rows)
        self.cli("run")
        self.assertTrue(marker.exists())

    def test_D4_topic_direction_uses_static_description_or_neutral_default(self):
        files = {}
        operation = dict(model_op(), type="project", scope="topic:demo", name="Review decision",
                         description="When checking this narrow feature")
        today, batch = NOW.date().isoformat(), identifier(NOW)
        apply_operations(files, [operation], {"claude:fixture:1"}, [], today, batch, known_topics={"demo"})
        for name in ("MEMORY.md", "projects/demo/MEMORY.md"):
            direction_line = next(line for line in files[name].splitlines() if "相关决定与事实" in line)
            self.assertIn("demo", direction_line)
        self.assertNotIn("When checking this narrow feature", files["MEMORY.md"])
        self.assertNotIn(".state/directions.json", files)
        directions = files[".state/directions.json"] = '{"demo": "Historic description."}\n'
        operation.update(op="update", target="projects/demo/review-decision.md", direction="Build a readable demo.")
        apply_operations(files, [operation], {"claude:fixture:1"}, [], today, batch, known_topics={"demo"})
        self.assertEqual(files[".state/directions.json"], directions)
        for name in ("MEMORY.md", "projects/demo/MEMORY.md"):
            self.assertIn("Historic description.", files[name])
            self.assertNotIn("Build a readable demo.", files[name])
            self.assertNotIn("相关决定与事实", files[name])
