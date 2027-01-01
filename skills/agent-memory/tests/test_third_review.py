"""Regressions for progress-record collisions, ordering and decision time."""
from datetime import datetime
import json
import os
import time
from pathlib import Path
from unittest.mock import patch

from test_memory import Fixture, NOW, claude_rows, codex_message, write_rows
from collect import collect
from filter import scrub
from pipeline import select_sessions
from publish import read_rows, read_sources


ROLLOUTS = ("rollout-2026-12-01T10-00-00-019ae0b1-3f9e-7c42-9b1e-5d7a3c2e8f41",  # check-public:ignore
            "rollout-2026-12-01T11-00-00-019ae0b2-4a1d-7e63-8c2f-6b8d4e3f9a52")  # check-public:ignore


class ThirdReview(Fixture):
    def summary(self, result):
        line = result.stdout.splitlines()[-1]
        self.assertTrue(line.startswith("summary "), result.stdout + result.stderr)
        return json.loads(line.removeprefix("summary "))

    def collect_once(self, sources, since):
        with patch.dict(os.environ, self.env):
            self.counts, candidates, _ = collect(self.config, sources, {}, {}, since, time.time() + 1, [])
        return candidates

    def test_subagent_transcript_keeps_parent_progress(self):
        write_rows(self.claude, claude_rows())
        self.cli("run")
        before = read_sources(self.store.snapshot())
        self.assertEqual(len(before), 1)
        subagent = self.claude.parent / "session-one" / "subagents" / "agent-1.jsonl"
        write_rows(subagent, claude_rows("Helper work.", sid="session-one", sidechain=True))
        for _ in range(2):
            summary = self.summary(self.cli("run"))
            self.assertEqual(summary["distill_calls"], 0)
        self.assertEqual(read_sources(self.store.snapshot()), before)

    def test_redacted_codex_paths_do_not_share_progress(self):
        folder = Path(self.config["codex_dir"]) / "sessions"
        for name in ROLLOUTS:
            self.assertIn("[REDACTED]", scrub(str(folder / name)))  # precondition: names collide once scrubbed
            write_rows(folder / f"{name}.jsonl", [
                {"type": "session_meta", "payload": {"id": name[-36:], "cwd": "/srv/project", "source": "cli"}},
                {"type": "event_msg", "payload": {"type": "task_started"}},
                codex_message("user", "Prefer short reviews."),
                codex_message("assistant", "Recorded.", "final_answer"),
                {"type": "event_msg", "payload": {"type": "task_complete"}}])
        sources = {}
        first = self.collect_once(sources, 0)
        self.assertEqual(len(first), 2, self.counts)
        for candidate in first:
            sources[candidate["key"]] = candidate["state"]
        self.assertEqual(self.collect_once(sources, NOW.timestamp()), [])
        # Rows written before path ids existed still resume through the session id in the filename.
        legacy = {key: {k: v for k, v in row.items() if k != "path_id"} for key, row in sources.items()}
        self.assertEqual(self.collect_once(legacy, NOW.timestamp()), [])

    def test_fresh_sessions_are_processed_oldest_first(self):
        rows = [{"turns": [1], "was_pending": False, "first": first, "key": str(first)} for first in (3, 1, 2)]
        self.assertEqual([row["key"] for row in select_sessions(rows, 3)], ["1", "2", "3"])

    def test_delayed_distillation_dates_entries_by_statement(self):
        said_at = "2026-11-10T08:00:00+00:00"
        user, answer = claude_rows()
        user["timestamp"] = answer["timestamp"] = said_at
        write_rows(self.claude, [user, answer])

        summary = self.summary(self.cli("run", "--since", "2026-11-01"))
        self.assertEqual((summary["candidates"], summary["deferred"]), (1, {}))
        files = self.store.snapshot()
        self.assertIn('confirmed: "2026-11-10"', files["global/review-format.md"])
        self.assertEqual(read_rows(files, ".state/pending.jsonl"), [])
        authored = self.store.git("log", "-1", "--format=%at").strip()
        self.assertEqual(int(authored), int(datetime.fromisoformat(said_at).timestamp()))

    def test_messages_from_other_agents_are_not_user_turns(self):
        rows = claude_rows('[T3 Code: the agent in T3 thread "abc" sent this message, not the user.]\n\nPrefer my plan.')
        write_rows(self.claude, rows)
        summary = self.summary(self.cli("run"))
        self.assertEqual(summary["distill_calls"], 0)
        self.assertEqual(summary["collect"].get("eligible", 0), 0)

    def test_update_that_repeats_the_targets_sources_is_applied(self):
        from publish import apply_operations
        from test_memory import model_op
        files = {}
        apply_operations(files, [model_op("claude:s:1")], {"claude:s:1"}, [], "2026-12-01", "b1")
        target = next(name for name in files if name.startswith("global/") and name.endswith(".md"))
        update = dict(model_op("claude:s:2", claim="Use very short reviews."), op="update", target=target,
                      sources=["claude:s:2", "claude:s:1"])
        counts, _, _ = apply_operations(files, [update], {"claude:s:2"}, [], "2026-12-02", "b2")
        self.assertEqual(counts["update"], 1)
        self.assertIn("very short", files[target])
        self.assertIn('"claude:s:1"', files[target])
