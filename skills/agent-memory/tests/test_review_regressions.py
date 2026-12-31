"""Regression coverage for the implementation review and live dry-run findings."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta
import fcntl
from io import StringIO
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from unittest.mock import patch

from test_memory import ENTRY, Fixture, NOW, SCRIPTS, STUB, claude_rows, model_op, write_rows
from collect import collect, topic_for
from common import dump, jsonl
from pipeline import identifier, run
from publish import apply_operations, read_sources, rebuild_indexes
from sessions import Session, read_session


class ReviewRegressions(Fixture):
    def configure(self, **updates):
        self.config.update(updates)
        (self.home / "config/agent-memory.json").write_text(dump(self.config))

    def stub(self, script):
        (self.root / "model-stub.py").write_text(script)

    def override_consolidate(self, body):
        self.stub(STUB[:STUB.index("else:\n    sources")] + "else:\n" + body)

    def summary(self, result):
        line = result.stdout.splitlines()[-1]
        self.assertTrue(line.startswith("summary "), result.stdout + result.stderr)
        return json.loads(line.removeprefix("summary "))

    def batches(self):
        return [json.loads(value) for name, value in self.store.snapshot().items()
                if name.startswith(".state/batches/")]

    def test_R1_inline_credentials_never_enter_inbox_model_or_git(self):
        secrets = ("demo-value", "short-sess", "short-color", "short-basic", "raw-cookie", "empty-first")
        request = ("Prefer compact reviews. 请求头为 Authorization: Bearer " + secrets[0]
                   + "，看板 https://dashboard.example.com/query 和 192.0.2.15\n"
                   + "请求头为 Cookie: session=" + secrets[1] + "; color=" + secrets[2]
                   + "，联系人 reader@example.com\n"
                   + "HTTP Header Proxy-Authorization: Basic " + secrets[3] + " host.example.com\n"
                   + "Cookie header value Cookie: " + secrets[4] + "\n"
                   + "请求头为 Cookie: theme=; sid=" + secrets[5])
        note = self.cli("note", input=request).stdout.strip()
        content = (self.store.root / "inbox" / note).read_text()
        for secret in secrets:
            self.assertNotIn(secret, content)
        for coordinate in ("https://dashboard.example.com/query", "192.0.2.15",
                           "reader@example.com", "host.example.com"):
            self.assertIn(coordinate, content)
        write_rows(self.claude, claude_rows(request))
        checks = "\n".join(f"assert {secret!r} not in prompt" for secret in secrets)
        self.stub(STUB.replace('data = json.loads', checks + '\ndata = json.loads'))
        result = self.cli("run")
        files = self.store.snapshot()
        self.assertIn("Prefer compact reviews", read_sources(files)[0]["context"]["user"])
        committed = "\n".join(files.values()) + result.stdout + result.stderr
        for secret in secrets:
            self.assertNotIn(secret, committed)

    def test_R2_only_valid_acknowledged_note_ids_are_consumed(self):
        ids = [self.cli("note", text).stdout.strip()
               for text in ("Skip this entry.", "Conflicting entry.", "Omitted entry.", "Invalid entry.")]
        self.override_consolidate(
            "    ids = sorted(data['notes'])\n"
            "    ops = [{'op':'skip','reason':'already known'},{'op':'conflict','reason':'conflicting rule'},"
            "{'op':'add','sources':[ids[3]],'type':'user','scope':'topic:bad'}]\n"
            "    replies = [{'id':ids[0],'disposition':'skip','operation':0},"
            "{'id':ids[1],'disposition':'conflict','operation':1},"
            "{'id':ids[3],'disposition':'add','operation':2},"
            "{'id':'note:unknown','disposition':'skip','operation':0}]\n"
            "    print(json.dumps({'operations':ops,'note_dispositions':replies}))\n")
        self.cli("run")
        ids.sort()
        consumed = set(self.batches()[0]["notes"])
        self.assertEqual(len(consumed), 2)
        self.assertEqual({name for name,_ in self.store.notes()}, set(ids) - consumed)
        self.assertEqual(consumed, set(ids[:2]))

    def test_R2_omitted_note_survives_an_otherwise_valid_response(self):
        ids = sorted(self.cli("note", text).stdout.strip() for text in ("First entry.", "Second entry."))
        self.override_consolidate(
            "    note = sorted(data['notes'])[0]\n"
            "    print(json.dumps({'operations':[{'op':'skip','reason':'already known'}],"
            "'note_dispositions':[{'id':note,'disposition':'skip','operation':0}]}))\n")
        self.cli("run")
        self.assertEqual(self.batches()[0]["notes"], [ids[0]])
        self.assertEqual(set(dict(self.store.notes())), {ids[1]})

    def test_note_survives_an_acknowledged_update_with_a_missing_target(self):
        note = self.cli("note", "Update the review format.").stdout.strip()
        self.override_consolidate(
            "    note, = data['notes']\n"
            "    op = {'op':'update','target':'global/review-format.md','scope':'global','sources':[note]}\n"
            "    ack = {'id':note,'disposition':'update','operation':0}\n"
            "    print(json.dumps({'operations':[op],'note_dispositions':[ack]}))\n")
        result = self.cli("run")
        self.assertEqual(self.summary(result)["skips"]["missing-target"], 1)
        self.assertEqual(self.batches()[0]["notes"], [])
        self.assertIn(note, dict(self.store.notes()))

    def test_R3_production_fallback_envelopes_without_dispatch_ids(self):
        # Layout matches dispatch.sh output: a blank line follows the resume title.
        resume = ("# 续派（任务 fixture）\n\n"
                  "下面是自上次以来的变化或返工意见；原任务契约与约束仍然有效。\n\n"
                  "## 派发时的工作区快照（脚本自动采集，以此为准）\n")
        material = ("# 方案评审任务 fixture\n\n"
                    "本次评审的完整材料和要求在 /fixture/prompt.md，文件较长："
                    "先分段读到末尾，再按其中的要求评审。你的最后一条回复就是评审报告。")
        write_rows(self.claude, claude_rows(resume))
        agy = self.root / "agy.jsonl"
        write_rows(agy, [{"type":"USER_INPUT","source":"USER_EXPLICIT","content":material},
                         {"type":"PLANNER_RESPONSE","content":"Completed."}])
        for session in (Session("claude", self.claude), Session("agy", agy, depth=0)):
            with self.subTest(source=session.source):
                self.assertEqual(read_session(session, {}, ())[1], "dispatch-envelope")

    def test_R4_oversized_first_turn_does_not_block_next_day(self):
        first = claude_rows("Context " * 23000)
        second = claude_rows("Prefer brief reviews.")
        second[0]["uuid"] = "request-two"
        write_rows(self.claude, first + second)
        result = self.cli("run")
        initial = self.store.snapshot()
        row = read_sources(initial)[0]
        self.assertGreater(row["offset"], 120000)
        self.assertEqual(self.summary(result)["oversized_turns"], 1)
        self.assertIn(row["context"]["key"], row["seen"])
        tomorrow = NOW + timedelta(days=1, hours=2)
        with patch.dict(os.environ, self.env), self.store.locked(), redirect_stdout(StringIO()):
            run(self.store, self.config, tomorrow, (tomorrow - timedelta(days=1)).timestamp(), False)
        after = self.store.snapshot()
        self.assertIn("global/review-format.md", after)
        self.assertEqual(len(read_sources(after)[0]["seen"]), 2)

    def test_R5_large_existing_library_accepts_short_note(self):
        files = {}
        batch = identifier(NOW)
        operations = [dict(model_op(), name=f"Existing item {i}", claim="Repeated old context. " * 290)
                      for i in range(31)]
        apply_operations(files, operations, {"claude:fixture:1"}, [], {}, NOW.date().isoformat(), batch)
        tombs = [{"claim":"Old context. " * 300,"scope":"global","source_key":f"old:{i}"}
                 for i in range(38)]
        files[".state/tombstones.jsonl"] = jsonl(tombs)
        files[".state/batches/" + batch + ".json"] = dump({"notes":[]})
        self.store.commit(files, batch, "")
        note = self.cli("note", "Prefer brief reviews.").stdout.strip()
        self.cli("run")
        updated = self.store.snapshot()
        self.assertIn("global/review-format.md", updated)
        self.assertNotIn(note, dict(self.store.notes()))

    def project_batch(self, topic, direction, claim, update=False):
        files = self.store.snapshot()
        head = self.store.head()
        batch = identifier(NOW)
        source = "claude:fixture:" + ("change" if update else "base")
        op = dict(model_op(source, claim=claim), name="Project direction", type="project",
                  scope="topic:" + topic)
        if update:
            op.update(op="update", target=f"projects/{topic}/project-direction.md")
        apply_operations(files, [op], {source}, [], {}, NOW.date().isoformat(), batch, known_topics={topic})
        directions = json.loads(files.get(".state/directions.json", "{}"))
        directions[topic] = direction
        files[".state/directions.json"] = dump(directions)
        rebuild_indexes(files, directions)
        files[".state/batches/" + batch + ".json"] = dump({"notes":[]})
        self.store.commit(files, batch, head)
        return batch

    def test_R6_batch_revert_restores_direction_and_indexes(self):
        self.project_batch("example", "Old direction", "Original decision")
        batch = self.project_batch("example", "New direction", "Changed decision", update=True)
        self.cli("revert", batch)
        files = self.store.snapshot()
        self.assertIn("Original decision", files["projects/example/project-direction.md"])
        for name in ("MEMORY.md", "projects/example/MEMORY.md"):
            self.assertIn("Old direction", files[name])
            self.assertNotIn("New direction", files[name])

    def test_reverting_last_topic_entry_removes_empty_folder(self):
        batch = self.project_batch("lonely", "Direction", "Only decision")
        self.cli("revert", batch)
        self.assertFalse((self.store.root / "projects/lonely").exists())
        self.assertNotIn("lonely", self.store.snapshot()["MEMORY.md"])

    def test_same_filename_entries_are_both_published(self):
        # Two Chinese titles that both reduce to "bot" used to drop the second entry as a conflict.
        files = {}
        today, batch = NOW.date().isoformat(), identifier(NOW)
        ops = [dict(model_op("claude:fixture:a", claim="First claim."), name="Bot 侧栏排序"),
               dict(model_op("claude:fixture:b", claim="Second claim."), name="Bot 工作区导航"),
               dict(model_op("claude:fixture:c", claim="Third claim."), name="任意", slug="reply-sends-confirmed-text"),
               dict(model_op("claude:fixture:d", claim="Fourth claim."), name="Ignored", slug="Not A Slug")]
        counts = apply_operations(files, ops, {"claude:fixture:a", "claude:fixture:b", "claude:fixture:c",
                                               "claude:fixture:d"}, [], {}, today, batch)[0]
        entries = sorted(name for name in files if name.startswith("global/"))
        self.assertEqual(counts["add"], 4, files.get(f"log/{today}.md"))
        self.assertIn("global/bot.md", entries)
        self.assertTrue(any(name.startswith("global/bot-") for name in entries), entries)
        self.assertIn("global/reply-sends-confirmed-text.md", entries)
        self.assertIn("global/ignored.md", entries)

    def test_rescan_rereads_sessions_that_published_nothing(self):
        self.stub("import json\nprint(json.dumps({'candidates': []}))\n")
        write_rows(self.claude, claude_rows())
        self.cli("run")
        again = self.cli("run")
        self.assertEqual(self.summary(again)["distill_calls"], 0)
        batch = next(name for name, value in self.store.snapshot().items()
                     if name.startswith(".state/batches/") and json.loads(value).get("sessions"))
        batch = batch.removeprefix(".state/batches/").removesuffix(".json")
        self.assertIn("rescan 1", self.cli("rescan", batch).stdout)
        since = (NOW - timedelta(days=1)).isoformat()
        self.assertEqual(self.summary(self.cli("run", "--since", since))["distill_calls"], 1)

    def test_rescan_preserves_colon_session_published_in_a_later_batch(self):
        published = "claude:team:published"
        unread = "claude:team:unread"
        rows = [{"source": "claude", "id": key.removeprefix("claude:"), "seen": [key + ":turn"],
                 "path": str(file), "offset": 0}
                for key, file in ((published, self.claude), (unread, self.claude.with_name("unread.jsonl")))]
        batch = identifier(NOW)
        files = {"MEMORY.md": "# Global memory\n\n", ".state/sources.jsonl": jsonl(rows),
                 f".state/batches/{batch}.json": dump({"notes": [], "sessions": [published, unread]})}
        self.legacy_commit(files, batch)
        write_rows(self.claude, claude_rows(sid="team:published"))
        self.cli("run", "--no-review")
        self.assertIn(ENTRY, self.store.snapshot())
        self.assertIn("rescan 1", self.cli("rescan", batch).stdout)
        self.assertEqual([row["id"] for row in read_sources(self.store.snapshot())], ["team:published"])

    def test_R7_remote_change_back_publishes_using_current_topic(self):
        repo = self.root / "repository"
        repo.mkdir()
        subprocess.run(["git","-C",str(repo),"init","-q"], check=True)
        ref_a, ref_b = "https://git.example.com/team/a", "https://git.example.com/team/b"
        subprocess.run(["git","-C",str(repo),"remote","add","origin",ref_a], check=True)
        state = {}
        first, _ = topic_for(str(repo), state, {})
        self.project_batch(first, "Start", "Decision")
        original = self.store.snapshot()[f"projects/{first}/project-direction.md"]
        subprocess.run(["git","-C",str(repo),"remote","set-url","origin",ref_b], check=True)
        second, _ = topic_for(str(repo), state, {})
        files = self.store.snapshot()
        batch = identifier(NOW)
        apply_operations(files, [], set(), [], state["topics"], NOW.date().isoformat(), batch)
        files[".state/batches/" + batch + ".json"] = dump({"notes":[]})
        self.store.commit(files, batch, self.store.head())
        self.assertEqual((first, second), ("a", "b"))
        self.assertEqual(files[f"projects/{second}/project-direction.md"], original)
        self.assertNotIn(f"projects/{first}/MEMORY.md", files)
        self.assertIn("Start", files[f"projects/{second}/MEMORY.md"])
        subprocess.run(["git","-C",str(repo),"remote","set-url","origin",ref_a], check=True)
        topic_for(str(repo), state, {})
        batch = identifier(NOW)
        apply_operations(files, [], set(), [], state["topics"], NOW.date().isoformat(), batch)
        files[".state/batches/" + batch + ".json"] = dump({"notes":[]})
        self.store.commit(files, batch, self.store.head())
        self.assertEqual(self.store.snapshot()[f"projects/{first}/project-direction.md"], original)
        self.assertEqual(state["topics"], {second:first})

    def test_alias_move_preserves_both_files_when_project_paths_collide(self):
        self.project_batch("old", "Old direction", "Old project decision")
        self.project_batch("new", "Current direction", "Current project decision")
        files = self.store.snapshot()
        old = files["projects/old/project-direction.md"]
        current = files["projects/new/project-direction.md"]
        batch = identifier(NOW)
        apply_operations(files, [], set(), [], {"old": "new"}, NOW.date().isoformat(), batch)
        files[f".state/batches/{batch}.json"] = dump({"notes": []})
        self.store.commit(files, batch, self.store.head())
        self.assertEqual(files["projects/new/project-direction-old.md"], old)
        self.assertEqual(files["projects/new/project-direction.md"], current)
        self.assertIn("Current direction", files["projects/new/MEMORY.md"])
        self.assertFalse((self.store.root / "projects/old").exists())

    def test_R8_unreadable_or_incomplete_rules_defer_inputs(self):
        rules = self.root / "rules.md"
        self.configure(global_rules=str(rules), rules_bytes=32)
        note = self.cli("note","Please retain this.").stdout.strip()
        write_rows(self.claude, claude_rows())
        rules.mkdir()
        for reason in ("rules-unreadable", "rules-incomplete"):
            result = self.cli("run")
            files = self.store.snapshot()
            self.assertIn(note, dict(self.store.notes()))
            self.assertIn(reason, files[".state/pending.jsonl"])
            self.assertIn(reason, self.summary(result)["deferred"])
            self.assertNotIn("global/review-format.md", files)
            if rules.is_dir():
                rules.rmdir()
                rules.write_text("Rule text. " * 14)
        rules.unlink()
        self.cli("run")
        self.assertIn("global/review-format.md", self.store.snapshot())

    def test_R9_dry_run_and_retries_share_budget_and_charge_usage(self):
        self.configure(model_retries=1)
        self.stub(
            "import json, pathlib, sys\n"
            f"marker = pathlib.Path({str(self.root / 'try-marker')!r})\n"
            "first = not marker.exists()\n"
            "marker.touch()\n"
            "print(json.dumps({'type':'turn.completed','usage':{'input_tokens':99,'output_tokens':17}}))\n"
            "if first: sys.exit(1)\n"
            "print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'{\"candidates\":[]}'}}))\n")
        write_rows(self.claude, claude_rows())
        first = self.cli("run", "--dry-run")
        ledger = self.home / "memory-budget.json"
        self.assertEqual(json.loads(ledger.read_text())["tokens"], 232)
        self.assertEqual(self.summary(first)["distill_calls"], 2)
        self.cli("run","--dry-run")
        self.assertEqual(json.loads(ledger.read_text())["tokens"], 348)
        self.configure(model_retries=0,daily_tokens=349)
        denied = self.cli("run","--dry-run")
        self.assertEqual(self.summary(denied)["distill_calls"],0)
        self.assertEqual(json.loads(ledger.read_text())["tokens"],348)
        self.assertFalse(self.store.root.exists())

    def test_missing_runtime_refunds_budget(self):
        # A timer whose PATH lacks node makes the codex launcher exit 127 before any model call.
        self.configure(model_retries=1)
        self.stub("import sys\nsys.exit(127)\n")
        write_rows(self.claude, claude_rows())
        result = self.cli("run", "--dry-run", check=False)
        self.assertIn("PATH", result.stderr)
        self.assertEqual(self.summary(result)["distill_calls"], 2)
        ledger = self.home / "memory-budget.json"
        self.assertEqual(json.loads(ledger.read_text())["tokens"] if ledger.exists() else 0, 0)

    def test_R10_recovers_writer_temp_from_actual_replace_interrupt(self):
        note = self.cli("note","Original note.").stdout.strip()
        concurrent = self.store.root / "inbox/.write-note-work"
        concurrent.write_text("In-progress note")
        files,batch,head = self.batch([note])
        code = """
import json, os, signal, sys
from pathlib import Path
sys.dont_write_bytecode=True
sys.path.insert(0, sys.argv[1])
from publish import Store
store = Store(Path(sys.argv[2]))
replace = os.replace
def interrupt(src, dst):
    if Path(dst).name == 'MEMORY.md':
        assert Path(src).is_file()
        os.kill(os.getpid(), signal.SIGKILL)
    replace(src, dst)
os.replace = interrupt
with store.locked():
    store.commit(*json.load(sys.stdin))
"""
        stopped = subprocess.run([sys.executable,"-I","-c",code,str(SCRIPTS),str(self.home)],
                                 input=dump([files,batch,head]), text=True, capture_output=True)
        self.assertEqual(stopped.returncode, -signal.SIGKILL, stopped.stderr)
        self.assertTrue(list(self.store.root.glob(".write-*")))
        projected_temps = []
        for folder in ("global", "projects/demo"):
            path = self.store.root / folder / ".write-interrupted"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Interrupted projection")
            projected_temps.append(path)
        marker = self.store.root / ".state/applied"
        self.assertFalse(marker.exists())
        root_temps = list(self.store.root.glob(".write-*"))
        with (self.home / ".memory.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = subprocess.run([sys.executable, "-I", str(SCRIPTS / "rstack-memory"), "status"],
                                    env=self.env, text=True, capture_output=True, timeout=10, check=True)
        status = json.loads(result.stdout)
        self.assertFalse(status["reconciled"])
        self.assertEqual(status["head"], self.store.head())
        self.assertFalse(marker.exists())
        self.assertTrue(all(path.exists() for path in root_temps + projected_temps))
        self.cli("run", "--no-review")
        self.assertTrue(json.loads(self.cli("status").stdout)["reconciled"])
        self.assertFalse(list(self.store.root.glob(".write-*")))
        self.assertTrue(all(not path.exists() for path in projected_temps))
        self.assertEqual(concurrent.read_text(), "In-progress note")
        self.assertIn("MEMORY.md", self.store.snapshot())

    def test_report_only_writes_inbox_while_publish_lock_is_held(self):
        files, batch, head = self.batch()
        code = """
import os, runpy, sys
from pathlib import Path
script, entry, inbox = sys.argv[1:]
inbox = Path(inbox)
def check_write(event, args):
    if event == "open":
        path, _, flags = args
        paths = [path] if isinstance(path, (str, bytes)) and path != os.devnull and (
            flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)) else ()
    elif event == "os.rename":
        paths = args[:2]
    elif event in ("os.mkdir", "os.remove", "os.rmdir"):
        paths = args[:1]
    else:
        return
    assert all(Path(os.fsdecode(path)).is_relative_to(inbox) for path in paths), (event, paths)
sys.addaudithook(check_write)
sys.argv = [script, "report", entry, "--reason", "Check wording"]
runpy.run_path(script, run_name="__main__")
"""
        inbox = self.store.root / "inbox"
        with self.store.locked():
            head = self.store.commit(files, batch, head)
            result = subprocess.run([sys.executable, "-IB", "-c", code, str(SCRIPTS / "rstack-memory"),
                                     ENTRY, str(inbox)], env=self.env, cwd=self.root,
                                    capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        rid = result.stdout.strip()
        self.assertTrue((inbox / "reports" / f"{rid}.json").is_file())
        self.assertEqual(self.store.head(), head)

    def test_orphan_reports_get_a_revertible_cleanup_batch_without_model_calls(self):
        files, batch, head = self.batch()
        with self.store.locked():
            self.store.commit(files, batch, head)
        rid = self.cli("report", ENTRY, "--reason", "Check wording").stdout.strip()
        inbox = self.store.root / f"inbox/reports/{rid}.json"
        self.cli("revert", ENTRY)
        before = self.store.snapshot()
        head = self.store.head()
        self.stub("raise AssertionError('orphan must not reach the model')")
        preview = json.loads(self.cli("review", "--dry-run").stdout.removeprefix("review "))
        self.assertEqual(preview, {"selected": 0, "calls": 0, "reports": 1, "dry_run": True})
        self.assertEqual(self.store.head(), head)
        self.assertTrue(inbox.exists())
        result = json.loads(self.cli("review").stdout.removeprefix("review "))
        self.assertEqual(result, {"selected": 0, "calls": 0, "reports": 1, "dry_run": False})
        self.assertFalse((self.home / "memory-budget.json").exists())
        self.assertFalse(inbox.exists())
        batch = self.store.git("log", "-1", "--format=%(trailers:key=Memory-Batch,valueonly)").strip()
        manifest = json.loads(self.store.snapshot()[f".state/batches/{batch}.json"])
        self.assertEqual(manifest["kind"], "review")
        self.assertEqual(manifest["reports"], [rid])
        self.cli("revert", batch)
        after = self.store.snapshot()
        self.assertEqual({name: value for name, value in after.items() if not name.startswith(".state/batches/")},
                         {name: value for name, value in before.items() if not name.startswith(".state/batches/")})
        self.assertFalse(inbox.exists())

    def test_R11_corrupt_middle_line_resynchronizes_partial_tail_stays_pending(self):
        first = claude_rows("Prefer this incomplete turn.")[:1]
        follow = claude_rows("Prefer complete turns.")
        follow[0]["uuid"] = "next-turn"
        write_rows(self.claude, first)
        with self.claude.open("ab") as handle:
            handle.write(b"{bad completely written line}\n")
        write_rows(self.claude, follow, append=True)
        with self.claude.open("ab") as handle:
            handle.write(b'{"type":')
        outcome = self.cli("run")
        files = self.store.snapshot()
        state = read_sources(files)[0]
        self.assertEqual(state["context"]["user"],"Prefer complete turns.")
        self.assertEqual(len(state["seen"]),1)
        self.assertIn("incomplete", files[".state/pending.jsonl"])
        self.assertEqual(self.summary(outcome)["collect"]["corrupt_records"], 1)
        self.assertNotIn("bad completely written line", "\n".join(files.values()))

    def test_D1_only_verified_headless_and_temporary_cwds_are_excluded(self):
        for i,(entrypoint,cwd) in enumerate((
            ("sdk-cli","/workspace/ordinary"),("t3-code","/workspace/ordinary"),
            ("cli","/transient-zone/chief-one"),("cli","/workspace/ordinary"),
        )):
            rows = claude_rows(sid=f"source-{i}")
            rows[0].update(entrypoint=entrypoint,cwd=cwd)
            write_rows(self.claude.with_name(f"s-{i}.jsonl"),rows)
        codex = Path(self.config["codex_dir"]) / "sessions/rollout-headless.jsonl"
        write_rows(codex,[{"type":"session_meta","payload":{"id":"headless","source":"exec","cwd":"/workspace/ordinary"}}])
        config = {**self.config, "exclude_cwd_globs":["/transient-zone"]}
        with patch.dict(os.environ,self.env):
            counts, candidates, _ = collect(config, {}, {}, {}, NOW.timestamp()-86400,
                                              datetime.now().timestamp(), [])
        self.assertEqual(counts["claude-headless"],1)
        self.assertEqual(counts["codex-headless"],1)
        self.assertEqual(counts["excluded-cwd"],1)
        self.assertEqual({row["key"] for row in candidates},{"claude:source-1","claude:source-3"})

    def test_D1_default_temporary_roots_exclude_independently_of_entrypoint(self):
        custom_tmp = "/non-tmp-scratch"
        for i, cwd in enumerate(("/tmp/chief-fixture", f"{custom_tmp}/chief-fixture", "/workspace/ordinary")):
            rows = claude_rows(sid=f"temp-{i}")
            rows[0].update(entrypoint="t3-code", cwd=cwd)
            write_rows(self.claude.with_name(f"t-{i}.jsonl"), rows)
        default_config = {k: v for k, v in self.config.items() if k != "exclude_cwd_globs"}
        with patch.dict(os.environ, {**self.env, "TMPDIR": custom_tmp}):
            counts, candidates, _ = collect(default_config, {}, {}, {}, NOW.timestamp()-86400,
                                              datetime.now().timestamp(), [])
        self.assertEqual(counts["excluded-cwd"], 2)
        self.assertEqual({row["key"] for row in candidates}, {"claude:temp-2"})

    def test_bot_workspaces_in_any_t3_home_are_excluded(self):
        workspace = "/srv/dev-home/userdata/bots/bot-1/workspace/memory"
        rows = claude_rows(sid="bot-run")
        rows[0].update(cwd=workspace)
        write_rows(self.claude.with_name("bot.jsonl"), rows)
        with patch.dict(os.environ, self.env):
            counts, candidates, _ = collect(self.config, {}, {}, {}, NOW.timestamp()-86400,
                                              datetime.now().timestamp(), [])
        self.assertEqual(counts["bot-workspace"], 1)
        self.assertFalse(candidates)

    def test_D2_no_change_budget_and_failure_have_final_stats(self):
        empty = self.summary(self.cli("run","--dry-run"))
        self.assertEqual(empty["distill_calls"], 0)
        self.assertEqual(empty["candidates"], 0)
        self.assertEqual(empty["operations"], {})
        write_rows(self.claude,claude_rows())
        self.configure(daily_tokens=1)
        limited = self.summary(self.cli("run"))
        self.assertEqual(limited["deferred"]["budget"],1)
        self.assertTrue(any('"budget": 1' in value for name,value in self.store.snapshot().items()
                            if name.startswith("log/")))
        self.configure(daily_tokens=750000)
        self.stub("import sys; sys.exit(3)\n")
        error = self.cli("run", check=False)
        self.assertEqual(self.summary(error)["deferred"]["model-failure"],1)
        self.assertNotEqual(error.returncode,0)

    def test_D3_bad_scope_skips_only_invalid_operation(self):
        write_rows(self.claude, claude_rows())
        self.override_consolidate(
            "    key = data['candidates'][0]['evidence']['key']\n"
            "    op = {'op':'add','type':'user','scope':'global','name':'Review format',"
            "'description':'When reviewing code','claim':'Keep it concise.','why':'Easier to scan.',"
            "'sources':[key]}\n"
            "    bad = dict(op, scope='topic:bot-team', name='Invalid topic')\n"
            "    malformed = dict(op, op='update', target='global/review-format.md', sources=[{}])\n"
            "    retro = {'op':'to-retro','reason':'A recurring mistake'}\n"
            "    print(json.dumps({'operations':[bad,op,malformed,retro],'note_dispositions':[]}))\n")
        outcome = self.cli("run")
        files = self.store.snapshot()
        self.assertIn("global/review-format.md", files)
        self.assertNotIn("projects/bot-team/invalid-topic.md", files)
        self.assertEqual(self.summary(outcome)["skips"]["invalid-operation"], 3)
        self.assertEqual(len(read_sources(files)[0]["seen"]), 1)
        self.assertFalse(any(name.startswith("retro-candidates/") for name in files))
        self.assertTrue(any("scope" in value for name,value in files.items() if name.startswith("log/")))

    def test_non_repository_session_can_publish_to_known_project_only(self):
        repo = self.root / "known-project"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        self.configure(known_repos=[str(repo)])
        rows = claude_rows()
        rows[0]["cwd"] = "/"
        write_rows(self.claude, rows)
        self.stub("""import json, sys
data = json.loads(sys.stdin.read().splitlines()[-1])
if "turns" in data:
    assert data["topic"] == "" and data["known_topics"] == ["known-project"], data
    candidate = {"type": "feedback", "scope": "global", "claim": "Use brief reviews.",
                 "why": "They are easy to read.", "how": "Lead with findings.",
                 "evidence": {"key": data["turns"][0]["key"], "quote": "Prefer"}}
    known = dict(candidate, scope="topic:known-project")
    invented = dict(candidate, scope="topic:invented")
    print(json.dumps({"candidates": [known, invented, candidate]}))
else:
    assert data["known_topics"] == ["known-project"]
    candidate = data["candidates"][0]
    operation = {"op": "add", "type": "feedback", "scope": "topic:known-project", "name": "Brief review",
                 "description": "When reviewing", "claim": candidate["claim"], "why": candidate["why"],
                 "how": candidate["how"],
                 "sources": [candidate["evidence"]["key"]]}
    print(json.dumps({"operations": [operation, dict(operation, scope="topic:invented", name="Other"),
                                     dict(operation, scope="global")]}))
""")
        outcome = self.summary(self.cli("run"))
        self.assertEqual(outcome["skips"], {"invalid-candidate": 1, "invalid-operation": 1})
        self.assertTrue((self.store.root / "global/brief-review.md").exists())
        self.assertTrue((self.store.root / "projects/known-project/brief-review.md").exists())
        self.assertFalse((self.store.root / "projects/invented").exists())
