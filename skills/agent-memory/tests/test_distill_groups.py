"""Exercise grouped distillation through the CLI with recorded stub calls."""
from datetime import timedelta
import json
import subprocess

from test_memory import Fixture, NOW, claude_rows, write_rows
from common import dump
from pipeline import HINT_BYTES
from publish import read_rows


STUB = """import json, os, pathlib, sys
prompt = sys.stdin.read()
instructions, hint, raw = prompt.rsplit("\\n", 2)
data = json.loads(raw)
prepared_bytes = len((instructions + "\\n" + raw).encode())
with (pathlib.Path(os.environ["RSTACK_HOME"]) / "calls").open("a") as log:
    print(json.dumps([prepared_bytes, data]), file=log)

if "turns" not in data and "sessions" not in data:
    print(json.dumps({"operations": [{"op": "skip", "reason": "already known"}],
                      "candidate_dispositions": [{"id": c["candidate_id"], "disposition": "skip", "operation": 0}
                                                 for c in data["candidates"]]}))
    sys.exit(0)

grouped = "sessions" in data
sessions = data["sessions"] if grouped else [data]
buckets = [[{"type": "feedback", "scope": "global", "claim": turn["user"][:60],
             "why": "Apply this to future reviews.",
             "evidence": {"key": turn["key"], "quote": "Prefer"}}
            for turn in session["turns"]] for session in sessions]
if grouped:
    fault = os.environ.get("STUB_FAULT")
    if fault == "key":
        buckets[1][0]["evidence"]["key"] = sessions[0]["turns"][0]["key"]
    elif fault == "confirmation":
        buckets[1][0]["evidence"]["confirmed_statement"] = sessions[0]["turns"][0]["answer"]
    elif fault == "scope":
        buckets[1][0]["scope"] = "topic:unknown"
    elif fault == "process":
        sys.exit(3)
print(json.dumps({"candidates": buckets if grouped else buckets[0]}))
"""


class DistillGroups(Fixture):
    def setUp(self):
        super().setUp()
        (self.root / "model-stub.py").write_text(STUB)
        self.calls = self.home / "calls"

    def configure(self, **updates):
        self.config.update(updates)
        (self.home / "config/agent-memory.json").write_text(dump(self.config))

    def repo(self, name):
        repo = self.root / name
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "README.md").write_text(f"Repository context for {name}.")
        return repo

    def session(self, name, order, repo=None, bodies=None, append=False):
        file = self.claude.with_name(name + ".jsonl")
        rows = []
        for index, body in enumerate(bodies or [f"Prefer short reviews for {name}."]):
            user, answer = claude_rows(body, sid=name)
            when = (NOW - timedelta(minutes=10) + timedelta(seconds=order)).isoformat()
            user.update(uuid=f"request-{order}-{index}", timestamp=when)
            if repo:
                user["cwd"] = str(repo)
            answer.update(timestamp=when, message={"content": f"Recorded preference for {name}."})
            rows += [user, answer]
        write_rows(file, rows, append=append)
        return file

    def run_stub(self, *args, check=True):
        self.calls.unlink(missing_ok=True)
        result = self.cli("run", *args, check=check)
        summary = json.loads(result.stdout.splitlines()[-1].removeprefix("summary "))
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        distill = [(size, data) for size, data in calls if "sessions" in data or "turns" in data]
        self.assertEqual(summary["distill_calls"], len(distill))
        return result, summary, distill, [data for _, data in calls if "notes" in data]

    def states(self):
        return {row["id"]: row for row in read_rows(self.store.snapshot(), ".state/sources.jsonl")}

    def test_same_topic_groups_and_later_runs_of_that_topic_keep_their_position(self):
        first, second = self.repo("first-project"), self.repo("second-project")
        files = [self.session(f"review-{index}", index, repo)
                 for index, repo in enumerate([first, first, first, second, first])]
        _, summary, distill, consolidate = self.run_stub()
        self.assertEqual(summary["distill_calls"], 3)
        self.assertEqual([data["topic"] for _, data in distill], ["first-project", "second-project", "first-project"])
        members = distill[0][1]["sessions"]
        self.assertEqual(len(members), 3)
        self.assertEqual([session["turns"][0]["user"] for session in members],
                         [f"Prefer short reviews for review-{i}." for i in range(3)])
        states = self.states()
        for file in files:
            self.assertEqual(states[file.stem]["offset"], file.stat().st_size)
            self.assertEqual(len(states[file.stem]["seen"]), 1)
        candidates = consolidate[0]["candidates"]
        self.assertEqual([row["claim"] for row in candidates],
                         [f"Prefer short reviews for review-{i}." for i in range(5)])
        self.assertTrue(all(row["said_at"] for row in candidates))
        self.assertEqual(consolidate[0]["contexts"]["first-project"]["repository_docs"]["README.md"],
                         "Repository context for first-project.")

    def assert_group_failure(self, fault):
        self.session("first", 0)
        self.session("second", 1)
        self.run_stub()
        before = self.states()
        self.session("first", 2, append=True)
        self.session("second", 3, append=True)
        self.env["STUB_FAULT"] = fault
        result, summary, distill, consolidate = self.run_stub(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(distill), 1)
        self.assertEqual(len(distill[0][1]["sessions"]), 2)
        self.assertEqual(consolidate, [])
        self.assertEqual(summary["deferred"], {"model-failure": 2})
        self.assertEqual(self.states(), before)
        pending = read_rows(self.store.snapshot(), ".state/pending.jsonl")
        self.assertEqual({row["key"]: row["reason"] for row in pending},
                         {"claude:first": "model-failure", "claude:second": "model-failure"})

    def test_foreign_evidence_key_fails_entire_group(self):
        self.assert_group_failure("key")

    def test_foreign_confirmation_fails_entire_group(self):
        self.assert_group_failure("confirmation")

    def test_invocation_failure_defers_entire_group(self):
        self.assert_group_failure("process")

    def test_invalid_scope_fails_entire_group(self):
        self.assert_group_failure("scope")

    def test_sliced_session_stays_single_between_two_groups(self):
        for index in range(5):
            bodies = [f"Prefer review {i}. " + "Long review details. " * 1800 for i in range(4)] if index == 2 else None
            self.session(f"review-{index}", index, bodies=bodies)
        _, summary, distill, _ = self.run_stub()
        self.assertEqual([len(data.get("sessions", [])) for _, data in distill], [2, 0, 2])
        self.assertEqual(len(distill[1][1]["turns"]), 2)
        self.assertEqual(len(self.states()["review-2"]["seen"]), 2)
        self.assertEqual(summary["deferred"], {"budget": 1})
        _, summary, distill, _ = self.run_stub()
        self.assertEqual(len(distill), 1)
        self.assertEqual(len(self.states()["review-2"]["seen"]), 4)
        self.assertEqual(summary["pending"], 0)

    def test_session_limit_splits_adjacent_empty_topic_sessions(self):
        self.configure(distill_group_sessions=2)
        for index in range(5):
            self.session(f"review-{index}", index)
        _, summary, distill, _ = self.run_stub()
        self.assertEqual([len(data.get("sessions", [])) for _, data in distill], [2, 2, 0])
        self.assertEqual(summary["pending"], 0)

    def test_group_preserves_pending_and_fresh_selection_order(self):
        self.configure(max_sessions=1)
        self.session("done", 0)
        self.session("pending-old", 2)
        self.session("pending-new", 4)
        _, summary, _, _ = self.run_stub()
        self.assertEqual(summary["deferred"], {"session-limit": 2})

        self.configure(max_sessions=40)
        self.session("fresh-old", 1)
        self.session("fresh-new", 3)
        _, summary, distill, _ = self.run_stub()
        self.assertEqual(len(distill), 1)
        sessions = distill[0][1]["sessions"]
        self.assertEqual([session["turns"][0]["user"] for session in sessions],
                         [f"Prefer short reviews for {name}." for name in
                          ("pending-old", "fresh-old", "pending-new", "fresh-new")])
        self.assertEqual(summary["pending"], 0)

    def test_until_partial_session_stays_single(self):
        self.session("partial", 0)
        self.session("partial", 4, append=True)
        self.session("early-one", 1)
        self.session("early-two", 2)
        cutoff = (NOW - timedelta(minutes=10) + timedelta(seconds=3)).isoformat()
        _, summary, distill, _ = self.run_stub("--until", cutoff)
        self.assertEqual(len(distill), 2)
        self.assertEqual(len(distill[0][1]["turns"]), 1)
        self.assertEqual(len(distill[1][1]["sessions"]), 2)
        self.assertEqual(summary["deferred"], {"until": 1})
        self.assertEqual(len(self.states()["partial"]["seen"]), 1)

    def test_group_byte_limit_counts_the_prepared_utf8_input(self):
        for index in range(2):
            self.session(f"review-{index}", index, bodies=["Prefer 简短评审。"])
        _, _, distill, _ = self.run_stub("--dry-run")
        (size, grouped), = distill
        self.assertEqual(len(grouped["sessions"]), 2)
        self.configure(distill_group_bytes=size)
        _, _, distill, _ = self.run_stub("--dry-run")
        self.assertEqual(distill, [(size, grouped)])
        self.configure(distill_group_bytes=size - 1)
        _, summary, distill, _ = self.run_stub()
        self.assertEqual(summary["distill_calls"], 2)
        self.assertTrue(all("turns" in data for _, data in distill))

    def test_group_must_fit_with_consolidation_reserve(self):
        self.session("first", 0)
        self.session("second", 1)
        _, preview, distill, _ = self.run_stub("--dry-run")
        (size, grouped), = distill
        self.assertEqual(len(grouped["sessions"]), 2)
        reserve = 12000
        self.configure(consolidation_reserve=reserve,
                       daily_tokens=preview["budget_charged"] + size + HINT_BYTES + reserve + 127)
        _, summary, distill, consolidate = self.run_stub()
        self.assertEqual(len(distill), 1)
        self.assertEqual(distill[0][1]["turns"][0]["user"], "Prefer short reviews for first.")
        self.assertEqual(len(consolidate), 1)
        self.assertEqual(summary["deferred"], {"budget": 1})
        self.assertEqual(set(self.states()), {"first"})
