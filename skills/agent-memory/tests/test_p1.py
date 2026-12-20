from collections import defaultdict
from datetime import date, datetime, timezone
import json
import shutil
import subprocess

from test_memory import ENTRY, Fixture, claude_rows, write_rows
from common import dump
from test_p0 import PUBLISH_RETRY_STUB
from pipeline import Budget, identifier
from publish import REVIEW_STATE, parse_entry, rebuild_indexes, render_entry
from review import choose, diff_paths, expired, fragment, repo_head


REVIEW_STUB = """
import json
import sys

data = json.loads(sys.stdin.read().splitlines()[-1])
reviews = []
reports = []
for item in data["entries"]:
    assert item["old_hash"] == __import__("hashlib").sha256(item["entry"].encode()).hexdigest()
    reviews.append({"target": item["target"], "old_hash": item["old_hash"], "verdict": "suggest-update",
                    "note": "Check this preference again.", "verification": "Compared the report and entry.",
                    "aliases": ["Former label", " former   LABEL "]})
    for report in item["reports"]:
        reports.append({key: report[key] for key in ("id", "target", "old_hash")})
        reports[-1]["disposition"] = "checked"
print(json.dumps({"reviews": reviews, "report_dispositions": reports}))
"""


class ReviewTests(Fixture):
    def seed(self):
        files, batch, head = self.batch()
        with self.store.locked():
            self.store.commit(files, batch, head)
        (self.root / "model-stub.py").write_text(REVIEW_STUB)
        return self.store.snapshot()

    def test_report_dedup_dry_run_publish_and_revert(self):
        before = self.seed()
        head = self.store.head()
        report_id = self.cli("report", "review-format", "--reason", "Check the wording").stdout.strip()
        duplicate = self.cli("report", str(self.store.root / ENTRY), "--reason", "Same version").stdout.strip()
        self.assertEqual(report_id, duplicate)
        report = self.store.root / "inbox" / "reports" / (report_id + ".json")
        self.assertEqual(report.stat().st_mode & 0o777, 0o600)
        self.assertEqual(report.parent.stat().st_mode & 0o777, 0o700)
        dry = self.cli("review", "--dry-run")
        self.assertEqual(json.loads(dry.stdout.removeprefix("review "))["accepted"], 1)
        self.assertEqual(self.store.head(), head)
        self.assertTrue(report.exists())
        self.cli("review")
        after = self.store.snapshot()
        state = json.loads(after[REVIEW_STATE])[ENTRY]
        self.assertEqual(state["status"], "needs-verify")
        self.assertEqual(state["aliases"], ["Former label"])
        self.assertEqual(after[ENTRY], before[ENTRY])
        self.assertFalse(report.exists())
        self.assertIn("[待核实]", self.cli("find", "former").stdout)
        batch = self.store.git("log", "-1", "--format=%(trailers:key=Memory-Batch,valueonly)").strip()
        manifest = json.loads(after[f".state/batches/{batch}.json"])
        self.assertEqual(manifest["kind"], "review")
        self.assertEqual(manifest["reports"], [report_id])
        reviewed_head = self.store.head()
        self.assertIn('"calls": 0', self.cli("review").stdout)
        self.assertEqual(self.store.head(), reviewed_head)
        self.cli("revert", batch)
        reverted = self.store.snapshot()
        self.assertNotIn(REVIEW_STATE, reverted)
        self.assertEqual({key: value for key, value in reverted.items() if not key.startswith(".state/batches/")},
                         {key: value for key, value in before.items() if not key.startswith(".state/batches/")})

    def test_applied_marker_and_automatic_review(self):
        before = self.seed()
        marker = self.store.root / ".state" / "applied"
        marker.unlink()
        self.assertNotEqual(self.cli("review", "--dry-run", check=False).returncode, 0)
        self.assertFalse(marker.exists())
        self.cli("run", "--no-review")
        self.assertNotIn(REVIEW_STATE, self.store.snapshot())
        self.cli("run")
        after = self.store.snapshot()
        self.assertIn(REVIEW_STATE, after)
        self.assertEqual(before[ENTRY], after[ENTRY])

    def test_rename_and_delete_trigger_before_cooldown(self):
        repo = self.root / "project"
        repo.mkdir()
        git = ["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com"]
        subprocess.run([*git, "init", "-q"], check=True)
        former = "former-skill.md"
        removed = "deprecated-guide.md"
        (repo / former).write_text("Skill instructions.\n")
        (repo / removed).write_text("Old instructions.\n")
        subprocess.run([*git, "add", former, removed], check=True)
        subprocess.run([*git, "commit", "-qm", "Initial"], check=True)
        old = repo_head(repo)
        subprocess.run([*git, "mv", former, "new-skill.md"], check=True)
        subprocess.run([*git, "rm", "-q", removed], check=True)
        subprocess.run([*git, "commit", "-qm", "Rename and delete"], check=True)
        self.assertCountEqual(diff_paths(repo, old, repo_head(repo)), [former, "new-skill.md", removed])

        now = datetime.now(timezone.utc)
        before = self.seed()
        fields, _ = parse_entry(before[ENTRY])
        target = "projects/project/review-format.md"
        files = {target: render_entry(fields, f"See {former}.")}
        state = {target: {"repo_head": old, "last_reviewed": now.date().isoformat()}}
        chosen = choose(files, state, defaultdict(list), {"project": str(repo)}, now, {}, None, False)
        self.assertEqual([item["target"] for item, _ in chosen], [target])

    def test_review_usage_subquota_and_total_share_actual_charge(self):
        today = datetime.now(timezone.utc).date().isoformat()
        config = {"daily_tokens": 10000, "review_budget_ratio": 0.1}
        review = Budget(self.home, config, today, review=True)
        self.assertEqual(review.reserve_call(800, 0), 200)
        review.reconcile(1000, 1050)
        self.assertIsNone(Budget(self.home, config, today, review=True).reserve_call(1, 0))
        regular = Budget(self.home, config, today)
        self.assertEqual(regular.spent, 1050)
        regular.reserve_call(100, 0)
        ledger = json.loads(regular.ledger.read_text())
        self.assertEqual(ledger["review_days"][today], 1050)

    def publish_fixture(self, files):
        batch = identifier(datetime.now(timezone.utc))
        files[f".state/batches/{batch}.json"] = dump({"notes": []})
        rebuild_indexes(files, {})
        with self.store.locked():
            self.store.commit(files, batch, self.store.head())

    def test_fragment_redacts_before_selecting_lines(self):
        begin = "-----BEGIN " + "PRIVATE KEY-----"
        end = "-----END " + "PRIVATE KEY-----"
        private_line = "private body words that do not look like a token"
        body = (private_line + "\n") * 30
        fixture = self.root / "fixture.md"
        fixture.write_text("public header\n" + begin + "\n" + body + end + "\n")
        self.assertNotIn(private_line, fragment(self.root, fixture.name, 15))
        self.assertIn("public header", fragment(self.root, fixture.name, 2))
        fixture.write_text("public header\n" + begin + "\n" + body * 200)
        self.assertNotIn(private_line, fragment(self.root, fixture.name, 15))

    def test_first_review_imports_unselected_legacy_state(self):
        files = self.seed()
        other = "projects/other/review-format.md"
        files[other] = files[ENTRY]
        self.publish_fixture(files)
        legacy = {ENTRY: {"aliases": [" Former   label ", "former label"], "status": "needs-verify",
                          "note": "Earlier observation."}}
        (self.store.root / REVIEW_STATE).write_text(dump({"entries": legacy}))
        self.cli("review", "--topic", "other")
        after = json.loads(self.store.snapshot()[REVIEW_STATE])
        self.assertEqual(after[ENTRY], {**legacy[ENTRY], "aliases": ["Former label"]})
        self.assertIn(other, after)
        batch = self.store.git("log", "-1", "--format=%(trailers:key=Memory-Batch,valueonly)").strip()
        self.cli("revert", batch)
        self.assertNotIn(REVIEW_STATE, self.store.snapshot())

    def test_alias_collision_moves_state_and_queued_report(self):
        files = self.seed()
        old = "projects/former/review-format.md"
        existing = "projects/current/review-format.md"
        moved = "projects/current/review-format-former.md"
        files[old] = files[ENTRY]
        fields, _ = parse_entry(files[ENTRY])
        files[existing] = render_entry(fields, "An independently written entry.")
        today = date.today().isoformat()
        old_state = {"aliases": ["Historical name"], "status": "ok", "last_reviewed": today}
        files[REVIEW_STATE] = dump({old: old_state, existing: {"last_reviewed": today, "status": "ok"}})
        self.publish_fixture(files)
        report_id = self.cli("report", old, "--reason", "Check the former entry").stdout.strip()
        files = self.store.snapshot()
        files[".state/aliases.json"] = dump({"topics": {"former": "current"}})
        self.publish_fixture(files)
        self.cli("run", "--no-review")
        after = self.store.snapshot()
        self.assertNotIn(old, after)
        self.assertEqual(after[moved], files[old])
        self.assertEqual(json.loads(after[REVIEW_STATE])[moved], old_state)
        self.assertEqual(self.cli("report", moved, "--reason", "Same report").stdout.strip(), report_id)
        result = self.cli("review", "--topic", "current")
        self.assertEqual(json.loads(result.stdout.removeprefix("review "))["reports"], 1)
        self.assertIn("Historical name", json.loads(self.store.snapshot()[REVIEW_STATE])[moved]["aliases"])

    def test_pending_candidate_budget_blocks_automatic_review(self):
        self.seed()
        write_rows(self.claude, claude_rows())
        stub = self.root / "model-stub.py"
        stub.write_text(PUBLISH_RETRY_STUB)
        self.cli("run", "--no-review")
        self.config["daily_tokens"] = 1
        (self.home / "config" / "agent-memory.json").write_text(dump(self.config))
        stub.write_text("raise AssertionError('unexpected call')")
        result = self.cli("run")
        summary = json.loads(result.stdout.splitlines()[-1].removeprefix("summary "))
        self.assertEqual(summary["pending_candidates"], 1)
        self.assertEqual(summary["skips"]["candidate-budget"], 1)
        self.assertNotIn("review ", result.stderr)
        self.assertNotIn(REVIEW_STATE, self.store.snapshot())

    def test_absolute_dates_with_cjk_and_invalid_dates(self):
        today = date(2026, 12, 20)
        self.assertTrue(expired("目标是2026-12-01前完成", today))
        self.assertTrue(expired("期限（2026-12-01）。", today))
        self.assertFalse(expired("期限（2026-02-30）。", today))
        self.assertFalse(expired("2026-12-20", today))
        self.assertTrue(expired("目标是2026-12-19前完成", today, "2026-12-18"))

    def test_reviewed_historical_date_yields_fast_slot(self):
        files = self.seed()
        fields, _ = parse_entry(files[ENTRY])
        files = {ENTRY: render_entry(fields, "目标是2026-12-01前完成"),
                 "global/second.md": render_entry(fields, "另一个目标是2026-12-01前完成")}
        now = datetime(2026, 12, 2, tzinfo=timezone.utc)
        config = {"review_max_entries": 1}
        first = choose(files, {}, defaultdict(list), {}, now, config, None, False)
        self.assertEqual(first[0][0]["target"], ENTRY)
        state = {ENTRY: {"last_reviewed": "2026-12-02", "status": "ok"}}
        tomorrow = now.replace(day=3)
        second = choose(files, state, defaultdict(list), {}, tomorrow, config, None, False)
        self.assertEqual(second[0][0]["target"], "global/second.md")

    def test_report_rejects_text_that_grows_past_caps_after_scrubbing(self):
        self.seed()
        for flag, limit in (("--reason", 4096), ("--evidence", 1024)):
            with self.subTest(flag=flag):
                text = "z" * (limit - len(" password=x")) + " password=x"
                result = self.cli("report", ENTRY, "--reason", "Check it", flag, text, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("4096", result.stderr)
        self.assertEqual(list((self.store.root / "inbox" / "reports").glob("*.json")), [])

    def test_invalid_surrogate_row_does_not_discard_other_review_or_report(self):
        files = self.seed()
        invalid = "global/second.md"
        files[invalid] = files[ENTRY]
        self.publish_fixture(files)
        report_id = self.cli("report", ENTRY, "--reason", "Check valid entry").stdout.strip()
        stub = REVIEW_STUB.replace(
            'print(json.dumps(', r'reviews[-1]["note"] = "\ud800"' + "\n" + 'print(json.dumps(')
        (self.root / "model-stub.py").write_text(stub)
        output = json.loads(self.cli("review").stdout.removeprefix("review "))
        self.assertEqual(output["accepted"], 1)
        self.assertEqual(output["invalid_reviews"], 1)
        state = json.loads(self.store.snapshot()[REVIEW_STATE])
        self.assertIn(ENTRY, state)
        self.assertNotIn(invalid, state)
        self.assertFalse((self.store.root / "inbox" / "reports" / (report_id + ".json")).exists())

    def test_stale_report_repo_does_not_read_target_repo_file(self):
        repo_a = self.root / "repo-a"
        repo_b = self.root / "repo-b"
        for repo in (repo_a, repo_b):
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
            (repo / "config.txt").write_text(f"secret-from-{repo.name}\n")
        target = "projects/repo-b/entry.md"
        files = {target: render_entry({"name": "Entry", "description": "When checking", "confirmed": "2026-12-01",
                                       "type": "project", "sources": ["claude:s1:1"]},
                                      "Check config.\n\n**Why:** Rationale.")}
        files[".state/aliases.json"] = dump({"keys": {str(repo_b): "repo-b"}}) + "\n"
        self.publish_fixture(files)
        row = {"id": "20261220T000000.11111111.22222222", "target": target, "old_hash": "a" * 64,
               "reason": "Changed", "evidence": "config.txt:1", "topic": "repo-a", "repo": str(repo_a)}
        # Delete repo-a so its saved locator is stale; must NOT fall back to repo-b's config.txt.
        shutil.rmtree(repo_a)
        from review import evidence_for
        item = {"target": target, "project": "repo-b", "entry": files[target], "previous": {}, "repo_head": None}
        ev = evidence_for(item, [], [row], {"repo-b": str(repo_b)}, self.config)
        self.assertFalse(any(f.get("report") == row["id"] for f in ev["files"]))

    def test_many_large_reports_fit_incrementally_within_review_budget(self):
        self.seed()
        for i in range(10):
            self.cli("report", ENTRY, "--reason", f"Reason {i}: " + "detail " * 500, "--evidence", f"doc-{i}.md:1")
        (self.home / "config" / "agent-memory.json").write_text(dump({
            **self.config, "daily_tokens": 120000, "review_budget_ratio": 0.10, "output_token_reserve": 500,
        }))
        (self.root / "model-stub.py").write_text(REVIEW_STUB)
        out = json.loads(self.cli("review").stdout.removeprefix("review "))
        self.assertEqual(out["accepted"], 1)
        self.assertGreaterEqual(out["reports"], 1)
        self.assertLess(out["reports"], 10)

    def test_corrupt_legacy_review_state_does_not_fail_successful_incremental_run(self):
        write_rows(self.claude, claude_rows("Prefer short reviews."))
        self.store.root.mkdir(parents=True, exist_ok=True)
        (self.store.root / ".state").mkdir(parents=True, exist_ok=True)
        (self.store.root / ".state" / "review-state.json").write_text("{corrupt json")
        result = self.cli("run")
        self.assertEqual(result.returncode, 0)
        self.assertIn("review ", result.stderr)
        standalone = self.cli("review", check=False)
        self.assertNotEqual(standalone.returncode, 0)

    def test_initial_state_imports_legacy_entries_through_alias_moves(self):
        target = "projects/new-proj/item.md"
        files = {target: render_entry({"name": "Item", "description": "When used", "confirmed": "2026-12-01",
                                       "type": "user", "sources": ["claude:s1:1"]}, "Fact.")}
        self.publish_fixture(files)
        (self.store.root / ".state" / "review-state.json").write_text(dump({
            "projects/old-proj/item.md": {"status": "needs-verify", "aliases": ["legacy-name"], "note": "Check"}
        }))
        from review import initial_state
        imported = initial_state(self.store, files, {"entry_moves": {"projects/old-proj/item.md": target}})
        self.assertIn(target, imported)
        self.assertEqual(imported[target]["aliases"], ["legacy-name"])
