from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from collect import (BotSessions, collect, discover, dispatch_ids, excluded_cwd,
                     has_no_memory_marker, live_repo, no_memory_status, path,
                     t3_userdata_path, topic_for)
from common import MARKER, MemoryError, dump
from filter import scrub
from pipeline import identifier, repo_context
from publish import (Store, apply_operations, parse_entry, read_rows, read_sources,
                     render_entry, set_state, validate_files)
from review import known_repos
from sessions import Session, codex_retro_tool, read_session


NOW = datetime.now(timezone.utc)
TIME = (NOW - timedelta(minutes=1)).isoformat()
ENTRY = "global/review-format.md"
STUB = """import json, pathlib, sys
prompt = sys.stdin.read()
assert prompt.startswith("[RSTACK AGENT MEMORY INTERNAL v1]\\n")
assert not any(pathlib.Path.cwd().iterdir())
assert sys.argv[-1] == "-" and prompt not in sys.argv
assert sys.argv[1:4] == ["-a", "never", "exec"]
for flag in ("--ephemeral", "read-only", "mcp_servers={}", 'web_search="disabled"'):
    assert flag in sys.argv
data = json.loads(prompt.splitlines()[-1])

def distill(session):
    candidates = [
        {"type":"user", "scope":"global", "claim":"The user prefers a short review.",
         "why":"Use a short review during implementation.", "evidence":{"key":t["key"],"quote":"Prefer"}}
        for t in session["turns"] if t["user"].startswith("Prefer")]
    return candidates

if "sessions" in data:
    print(json.dumps({"candidates":[distill(session) for session in data["sessions"]]}))
elif "turns" in data:
    print(json.dumps({"candidates":distill(data)}))
else:
    sources = [c["evidence"]["key"] for c in data["candidates"]] + list(data["notes"])
    operations = [] if not sources else [{
       "op":"add", "type":"user", "scope":"global", "name":"Review format", "description":"When reviewing code",
       "claim":"The user's review format is concise.", "why":"Short reviews are easier to scan.", "sources":sources[:5]
    }]
    dispositions = [{"id":note,"disposition":"add","operation":0}
                    for note in data["notes"] if note in sources[:5]]
    print(json.dumps({"operations":operations,"note_dispositions":dispositions}))
"""


def write_rows(file, rows, append=False):
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("a" if append else "w") as handle:
        for row in rows:
            handle.write(dump(row) + "\n")


def claude_rows(body="Prefer short reviews.", sid="session-one", sidechain=False):
    return [
        {"type":"user", "sessionId":sid, "uuid":"request-one", "timestamp":TIME, "isSidechain":sidechain,
         "message":{"content":body}},
        {"type":"assistant", "timestamp":TIME, "isSidechain":sidechain,
         "message":{"content":[{"type":"text","text":"Recorded."}]}},
    ]


def codex_message(role, body, phase=None):
    return {"type":"response_item", "timestamp":TIME, "payload":{
        "type":"message", "role":role, "phase":phase, "content":[{"type":"text","text":body}]}}


def codex_event(kind):
    return {"type":"event_msg", "payload":{"type":kind}}


def model_op(source="claude:fixture:1", claim="Use short reviews."):
    return {"op":"add", "name":"Review format", "description":"When reviewing code",
            "type":"user", "scope":"global", "claim":claim, "why":"Readers can scan the feedback.",
            "sources":[source]}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        scratch = self.root / "scratch"
        scratch.mkdir()
        self.home = self.root / "rstack"
        self.home.mkdir()
        self.config = {"quiet_seconds":0, "dispatch_home":str(self.home),
                       "claude_dir":str(self.root/"claude"), "codex_dir":str(self.root/"codex"),
                       "exclude_cwd_globs":[str(scratch)],
                       "model_retries":0, "output_token_reserve":1000, "consolidation_reserve":1000}
        self.claude = Path(self.config["claude_dir"]) / "projects" / "workspace" / "session.jsonl"
        config_folder = self.home / "config"
        config_folder.mkdir()
        (config_folder / "agent-memory.json").write_text(dump(self.config))
        stub = self.root / "model-stub.py"
        stub.write_text(STUB)
        self.env = dict(os.environ, RSTACK_HOME=str(self.home), TMPDIR=str(scratch), GEMINI_HOME=str(self.root / "gemini"),
                        T3CODE_HOME=str(self.root / "t3"), MEMORY_CODEX_COMMAND=f"{sys.executable} {stub}",
                        MEMORY_MODEL="stub-sol", AGY_BRAIN_DIRS="", T3_USERDATA="")
        self.store = Store(self.home)

    def cli(self, *args, check=True, input=None):
        return subprocess.run([sys.executable,"-I",str(SCRIPTS/"rstack-memory"),*args], env=self.env,
                              capture_output=True, text=True, check=check, input=input, cwd=self.root)

    def legacy_commit(self, files, batch):
        # Seed historical tree data without routing it through new-commit validation.
        self.store.root.mkdir()
        self.store.git("init", "--quiet", "--template=", "--initial-branch=memory")
        rows = []
        for name, value in files.items():
            oid = self.store.git("hash-object", "-w", "--stdin", data=value).strip()
            rows.append(f"100644 {oid}\t{name}\0")
        self.store.git("update-index", "-z", "--index-info", data="".join(rows))
        tree = self.store.git("write-tree").strip()
        revision = self.store.git("commit-tree", tree, data=f"Historical batch\n\nMemory-Batch: {batch}\n").strip()
        self.store.git("update-ref", "HEAD", revision)
        return revision

    def batch(self, notes=()):
        before = self.store.snapshot()
        files = dict(before)
        batch = identifier(NOW)
        today = NOW.date().isoformat()
        apply_operations(files, [model_op()], {"claude:fixture:1"}, [], {}, today, batch)
        set_state(files, {}, {}, {})
        files[".state/batches/" + batch + ".json"] = dump({"notes":list(notes),"sources":[],"operations":[]}) + "\n"
        return files, batch, self.store.head()


class PipelineTests(Fixture):
    def test_model_stub_end_to_end_and_rerun(self):
        write_rows(self.claude, claude_rows())
        preview = self.cli("run","--dry-run").stdout
        self.assertIn("Review format", preview)
        self.assertFalse(self.store.root.exists())
        self.assertIn("published", self.cli("run").stdout)
        head = self.store.head()
        first = self.store.snapshot()
        self.assertIn(ENTRY, first)
        self.assertIn("When reviewing code", self.cli("find","Review").stdout)
        self.assertNotIn("concise", self.cli("find","Review").stdout)
        self.assertNotIn("published", self.cli("run").stdout)
        self.assertEqual(self.store.head(), head)
        self.assertEqual(self.store.snapshot(), first)

    def test_large_session_resumes_from_budget_slice(self):
        rows = []
        for i in range(4):
            user, final = claude_rows(f"Prefer short reviews for example {i}. " + "Long review details. " * 1800)
            user["uuid"] += str(i)
            rows.extend([user, final])
        write_rows(self.claude, rows)
        self.cli("run")
        first = self.store.snapshot()
        state = read_sources(first)[0]
        self.assertEqual(len(state["seen"]), 2)
        self.assertEqual(len(first[".state/pending.jsonl"].splitlines()), 1)
        self.assertLess(state["offset"], self.claude.stat().st_size)
        self.cli("run")
        last = self.store.snapshot()
        self.assertEqual(last[".state/pending.jsonl"], "")
        self.assertEqual(len(read_sources(last)[0]["seen"]), 4)

    def test_revert_hard_blocks_paraphrase_and_rewritten_transcript(self):
        write_rows(self.claude, claude_rows())
        self.cli("run")
        self.cli("revert",str(self.store.root/ENTRY))
        self.assertNotIn(ENTRY,self.store.snapshot())
        tomb = json.loads(self.store.snapshot()[".state/tombstones.jsonl"])
        self.assertIn("concise", tomb["claim"])
        replacement = self.claude.with_suffix(".new")
        self.claude.rename(replacement)
        write_rows(self.claude, claude_rows("Prefer brief reviews."))  # same event ID on a different inode
        self.cli("run")
        self.assertNotIn(ENTRY, self.store.snapshot())
        files = dict(self.store.snapshot())
        counts, _, _ = apply_operations(files, [model_op(tomb["source_key"], claim="Keep reviews brief.")],
                                          {tomb["source_key"]}, [tomb], {}, NOW.date().isoformat(), identifier(NOW))
        self.assertEqual(counts["skip"],1)
        self.assertNotIn(ENTRY,files)

    def test_archive_and_supersede_delete_entries_and_batch_revert_restores_them(self):
        for kind in ("archive", "supersede"):
            with self.subTest(kind=kind):
                files, batch, head = self.batch()
                original = files[ENTRY]
                self.store.commit(files, batch, head)
                source = f"claude:fixture:{kind}"
                batch = identifier(NOW)
                operation = {"op": kind, "target": ENTRY, "sources": [source]}
                if kind == "supersede":
                    operation = dict(model_op(source, claim="Review only the changed behavior."),
                                     **operation, name="Changed review format")
                counts, _, _ = apply_operations(files, [operation], {source}, [], {},
                                                 NOW.date().isoformat(), batch)
                self.assertEqual(counts[kind], 1)
                files[f".state/batches/{batch}.json"] = dump({"notes": []})
                self.store.commit(files, batch, self.store.head())
                self.assertNotIn(ENTRY, self.store.snapshot())
                self.assertFalse((self.store.root / ENTRY).exists())
                self.assertNotIn(ENTRY, files["MEMORY.md"])
                self.assertFalse((self.store.root / "archive").exists())
                replacement = "global/changed-review-format.md"
                self.assertEqual((self.store.root / replacement).exists(), kind == "supersede")
                self.cli("revert", batch)
                self.assertEqual((self.store.root / ENTRY).read_text(), original)
                self.assertIn(ENTRY, self.store.snapshot()["MEMORY.md"])
                self.assertFalse((self.store.root / replacement).exists())

    def test_layout_indexes_and_find_follow_scope_for_any_type(self):
        files = {}
        batch = identifier(NOW)
        operations = [
            dict(model_op(), type="feedback", scope="topic:demo",
                 how="Lead with the findings when reviewing."),
            dict(model_op(), type="reference", name="Review handbook", description="When looking up examples"),
        ]
        counts, _, _ = apply_operations(files, operations, {"claude:fixture:1"}, [], {},
                                         NOW.date().isoformat(), batch, known_topics={"demo"})
        self.assertEqual(counts["add"], 2)
        files[f".state/batches/{batch}.json"] = dump({"notes": []})
        self.store.commit(files, batch, "")
        project_entry = "projects/demo/review-format.md"
        global_entry = "global/review-handbook.md"
        for name, category in ((project_entry, "feedback"), (global_entry, "reference")):
            fields, body = parse_entry(files[name])
            self.assertEqual(set(fields), {"name", "description", "type", "sources", "confirmed"})
            self.assertEqual(fields["type"], category)
            expected = "Use short reviews.\n\n**Why:** Readers can scan the feedback."
            if category == "feedback":
                expected += "\n\n**How to apply:** Lead with the findings when reviewing."
            self.assertEqual(body, expected)
        self.assertEqual(files["MEMORY.md"], "# Global memory\n\n"
                         "- [Review handbook](global/review-handbook.md) — When looking up examples\n"
                         "- [demo](projects/demo/MEMORY.md) — demo 相关决定与事实\n")
        self.assertEqual(files["projects/demo/MEMORY.md"], "# demo\n\ndemo 相关决定与事实\n\n"
                         "- [Review format](review-format.md) — When reviewing code\n")
        result = self.cli("find", "review").stdout
        self.assertIn(project_entry, result)
        self.assertIn(global_entry, result)
        self.assertEqual(json.loads(self.cli("status").stdout)["entries"], 2)

    def test_feedback_without_how_does_not_block_reference_publication(self):
        files = {}
        batch = identifier(NOW)
        reference = dict(model_op(), type="reference", name="Review handbook",
                         claim="- Handbook: Engineering docs\n- Dashboard: Review queue")
        del reference["why"]
        operations = [dict(model_op(), type="feedback"), reference]
        counts, _, history = apply_operations(files, operations, {"claude:fixture:1"}, [], {},
                                              NOW.date().isoformat(), batch)
        self.assertEqual(counts["skip"], 1)
        self.assertEqual(history[0]["skip_reason"], "invalid-operation")
        self.assertNotIn(ENTRY, files)
        self.assertEqual(counts["add"], 1)
        files[f".state/batches/{batch}.json"] = dump({"notes": []})
        self.store.commit(files, batch, "")
        _, body = parse_entry(self.store.snapshot()["global/review-handbook.md"])
        self.assertEqual(body, reference["claim"])

    def test_revert_tombstones_only_the_claim_for_each_body_format(self):
        for fields in ({"type": "feedback", "how": "Lead with findings."},
                       {"type": "reference", "how": "Open the queue for pending reviews."},
                       {"type": "reference"}):
            with self.subTest(fields=fields):
                source = f"claude:fixture:{identifier(NOW)}"
                operation = dict(model_op(source), **fields)
                if operation["type"] == "reference":
                    del operation["why"]
                files = self.store.snapshot()
                batch = identifier(NOW)
                counts, _, _ = apply_operations(files, [operation], {source}, [], {},
                                                NOW.date().isoformat(), batch)
                self.assertEqual(counts["add"], 1)
                files[f".state/batches/{batch}.json"] = dump({"notes": []})
                self.store.commit(files, batch, self.store.head())
                self.cli("revert", str(self.store.root / ENTRY))
                tombstone = read_rows(self.store.snapshot(), ".state/tombstones.jsonl")[-1]
                self.assertEqual(tombstone, {"claim": operation["claim"], "scope": "global", "source_key": source})

    def test_legacy_feedback_survives_validation_later_publication_and_recovery(self):
        files, batch, head = self.batch()
        fields, body = parse_entry(files[ENTRY])
        files[ENTRY] = legacy = render_entry(dict(fields, type="feedback"), body)
        validate_files(files)
        first = self.store.commit(files, batch, head)

        follow_up = dict(model_op("claude:fixture:2"), name="Follow-up preference")
        batch = identifier(NOW)
        counts, _, _ = apply_operations(files, [follow_up], {"claude:fixture:2"}, [], {},
                                        NOW.date().isoformat(), batch)
        self.assertEqual(counts["add"], 1)
        files[f".state/batches/{batch}.json"] = dump({"notes": []})

        def interrupt(stage):
            if stage == "after-commit":
                raise RuntimeError("after-commit")

        with patch.object(self.store, "checkpoint", side_effect=interrupt):
            with self.assertRaisesRegex(RuntimeError, "after-commit"):
                self.store.commit(files, batch, first)
        applied = self.store.root / ".state/applied"
        self.assertEqual(applied.read_text().strip(), first)
        self.store.recover()
        self.assertEqual(applied.read_text().strip(), self.store.head())
        self.assertEqual(self.store.snapshot()[ENTRY], legacy)
        self.assertEqual((self.store.root / ENTRY).read_text(), legacy)
        self.assertTrue((self.store.root / "global/follow-up-preference.md").is_file())

    def test_consolidate_selects_native_memory_by_candidate_keywords(self):
        repo = self.root / "demo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        encoded = re.sub(r"[^A-Za-z0-9-]", "-", str(repo))
        native = Path(self.config["claude_dir"]) / "projects" / encoded / "memory"
        native.mkdir(parents=True)
        (native / "MEMORY.md").write_text("Directory\n" + "x" * 2000)
        for index in range(4):
            (native / f"irrelevant-{index}.md").write_text("Ordinary gardening.")
        for index in range(5):
            (native / f"observatory-{index}.md").write_text("Observatory handbook.")
        (native / "z-nebula.md").write_text("Observatory nebula handbook.")
        rows = claude_rows("Use the observatory handbook.")
        rows[0]["cwd"] = str(repo)
        write_rows(self.claude, rows)
        (self.root / "model-stub.py").write_text(r"""
import json
from pathlib import Path
import sys
data = json.loads(sys.stdin.read().splitlines()[-1])
if "turns" in data:
    print(json.dumps({"candidates": [{"type": "reference", "scope": "topic:demo",
        "claim": "Observatory", "how": "Nebula", "evidence": {
            "key": data["turns"][0]["key"], "quote": "observatory handbook"}}]}))
else:
    native = {Path(name).name: body for name, body in data["contexts"]["demo"]["native"].items()}
    assert set(native) == {"MEMORY.md", "z-nebula.md"} | {f"observatory-{i}.md" for i in range(4)}, native
    assert native["MEMORY.md"] == "Directory\n" + "x" * 1790
    print(json.dumps({"operations": [{"op": "skip", "reason": "already known"}]}))
""")
        result = self.cli("run")
        summary = json.loads(result.stdout.splitlines()[-1].removeprefix("summary "))
        self.assertEqual(summary["consolidate_calls"], 1)
        self.assertFalse(summary["skips"].get("consolidate-failure"))

    def test_concurrent_notes_only_consume_snapshot_ids(self):
        first = self.cli("note","First note.").stdout.strip()
        files, batch, head = self.batch([first])
        def checkpoint(stage):
            if stage == "stage":
                with ThreadPoolExecutor(max_workers=6) as pool:
                    newer.extend(pool.map(lambda i: self.cli("note", f"Parallel note {i}.").stdout.strip(), range(12)))
        newer = []
        with patch.object(self.store,"checkpoint",side_effect=checkpoint):
            self.store.commit(files,batch,head)
        self.assertEqual(len(set(newer)),12)
        self.assertEqual({name for name,_ in self.store.notes()},set(newer))

    def test_interruption_before_and_after_commit(self):
        base_files, base_batch, base_head = self.batch()
        self.store.commit(base_files,base_batch,base_head)
        applied_path = self.store.root/".state/applied"
        for stage in ("stage","before-commit","after-commit","materialize","write-batch",
                      "advance-watermarks","consume-note"):
            with self.subTest(stage=stage):
                head = self.store.head()
                before = self.store.snapshot()
                original = applied_path.read_text()
                current_note = self.cli("note","Another note.").stdout.strip()
                files, batch, _ = self.batch([current_note])
                set_state(files, {"claude:new": {"source": "claude", "id": "new", "path": "fixture",
                                                "offset": len(before)}}, {}, {})
                def checkpoint(current):
                    if stage == current:
                        raise RuntimeError(stage)
                with patch.object(self.store,"checkpoint",side_effect=checkpoint):
                    with self.assertRaisesRegex(RuntimeError,stage):
                        self.store.commit(files,batch,head)
                self.store.recover()
                manifest = self.store.root/".state/batches"/(batch+".json")
                if stage in ("stage","before-commit"):
                    self.assertEqual(self.store.head(),head)
                    self.assertEqual(self.store.snapshot(),before)
                    self.assertEqual(applied_path.read_text(),original)
                    self.assertFalse(manifest.exists())
                    self.assertTrue((self.store.root/"inbox"/current_note).exists())
                else:
                    self.assertNotEqual(self.store.head(),head)
                    self.assertEqual(self.store.snapshot(),files)
                    self.assertEqual(applied_path.read_text().strip(),self.store.head())
                    self.assertTrue(manifest.is_file())
                    self.assertFalse((self.store.root/"inbox"/current_note).exists())
                self.assertFalse(any(self.home.glob(".memory-stage-*")))

    def test_first_publish_process_kill_recovers_only_after_ref_is_visible(self):
        note = self.cli("note","Original note.").stdout.strip()
        files, batch, head = self.batch([note])
        code = """
import json, os, signal, sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
from publish import Store
store = Store(Path(sys.argv[2]))
def kill(stage):
    if sys.argv[3] == stage:
        os.kill(os.getpid(), signal.SIGKILL)
store.checkpoint = kill
with store.locked():
    store.commit(*json.load(sys.stdin))
"""
        for stage in ("before-commit", "after-commit"):
            stopped = subprocess.run([sys.executable,"-I","-c",code,str(SCRIPTS),str(self.home),stage],
                                     input=dump([files,batch,head]), text=True, capture_output=True)
            self.assertEqual(stopped.returncode,-signal.SIGKILL,stopped.stderr)
            self.assertEqual(bool(self.store.head()),stage == "after-commit")
            self.assertTrue((self.store.root/"inbox"/note).exists())
            status = json.loads(self.cli("status").stdout)
            self.assertEqual(status["reconciled"], stage == "before-commit")
            self.assertTrue((self.store.root/"inbox"/note).exists())
            self.assertFalse((self.store.root/ENTRY).exists())
            self.assertNotEqual(self.cli("revert", "missing-entry", check=False).returncode, 0)
            self.assertEqual((self.store.root/"inbox"/note).exists(),stage == "before-commit")
            self.assertEqual((self.store.root/ENTRY).exists(),stage == "after-commit")
            self.assertFalse(any(self.home.glob(".memory-stage-*")))

    def test_credentials_removed_from_model_and_every_persisted_surface(self):
        secrets = [
            "sk-"+"F0o1Abc1123"*4, "tokenValue-42", "myDatabasePassword",
            "onetime-signed-value", "bare-secret-cookie", "my-header-value", "short-password",
            "aZ4mM4dYDrkPzCBuFSUhjQ9a2tNHxYp8",
        ]
        text = (f"Prefer these safe coordinates. https://dashboard.example.com/board?tab=work&sig={secrets[3]}\n"
                f"https://reader:{secrets[2]}@dashboard.example.com/board\n"
                f"Token={secrets[1]}\nPASSWORD='{secrets[6]}'\nAuthorization: Bearer {secrets[5]}\n"
                f"Cookie: session={secrets[4]}\n{secrets[0]} {secrets[7]}\n"
                "192.0.2.3 build.example.com reader@example.com")
        filtered = scrub(text)
        self.assertEqual(scrub(filtered),filtered)
        for secret in secrets:
            self.assertNotIn(secret, filtered)
        for item in ("192.0.2.3","build.example.com","reader@example.com","https://dashboard.example.com/board?tab=work"):
            self.assertIn(item,filtered)
        write_rows(self.claude,claude_rows(text))
        note = self.cli("note",input=text).stdout.strip()
        self.assertEqual((self.store.root/"inbox"/note).read_text().strip(),filtered)
        stub = self.root/"model-stub.py"
        checks = "\n".join(f"assert {secret!r} not in prompt and {secret!r} not in repr(sys.argv)" for secret in secrets)
        stub.write_text(stub.read_text()+checks+"\n")
        result = self.cli("run")
        self.assertIn(ENTRY,self.store.snapshot())
        surfaces = result.stdout + result.stderr + "\n".join(self.store.snapshot().values())
        for file in self.store.root.rglob("*"):
            if file.is_file() and ".git" not in file.parts:
                surfaces += file.read_text()
        for secret in secrets:
            self.assertNotIn(secret,surfaces)

    def test_quoted_headers_and_opaque_credentials_keep_urls(self):
        value = scrub("curl -H 'Authorization: Bearer sample-password' https://dashboard.example.com/query "
                      '"Cookie": "id=short-value" host.example.com\n'
                      r"PASSWORD=an\ escaped\ password" "\n"
                      "G7m+glBv/BkQS9n+X7PgkZQy/sbSiJW1")
        self.assertIn("https://dashboard.example.com/query",value)
        self.assertIn("host.example.com",value)
        for credential in ("sample-password","short-value","escaped","G7m+glBv"):
            self.assertNotIn(credential,value)

    def test_repo_output_symlink_guard(self):
        link = self.root / "repo-output"
        link.symlink_to(SCRIPTS.parents[2], target_is_directory=True)
        with patch.dict(self.env,{"RSTACK_HOME":str(link/"blocked-memory-output")}):
            result = self.cli("note","No writes",check=False)
        self.assertNotEqual(result.returncode,0)
        self.assertIn("拒绝写入",result.stderr)


class CollectionTests(Fixture):
    def test_retro_script_execution_not_a_mention(self):
        user, final = claude_rows()
        tool = {"type":"assistant", "message":{"content":[{
            "type":"tool_use","name":"Bash","input":{"command":"sed -n '1,80p' skills/agent-retro/scripts/scan.py"}
        }]}}
        write_rows(self.claude, [user, tool, final])
        session = Session("claude", self.claude)
        self.assertEqual(read_session(session, {}, ())[1], "")
        tool["message"]["content"][0]["input"]["command"] = "cd workspace && python3 -I skills/agent-retro/scripts/scan.py --since yesterday"
        write_rows(self.claude, [user, tool, final])
        self.assertEqual(read_session(session, {}, ())[1], "retro")
        wrapper = "const result = await tools.exec_command({cmd:`set -o pipefail\n{}\n`})"
        self.assertTrue(codex_retro_tool({"name":"exec","input":wrapper.replace(
            "{}", "python3 -I skills/agent-retro/scripts/scan.py --since yesterday")}))
        self.assertFalse(codex_retro_tool({"name":"exec","input":wrapper.replace(
            "{}", "sed -n '1,20p' skills/agent-retro/scripts/scan.py")}))

    def test_watermark_and_reconciliation_with_first_line_cwd(self):
        file = self.root/"rollout.jsonl"
        meta = {"type":"session_meta","payload":{"id":"full-session-id","cwd":"/workspace/project",
                                                  "source":"cli"}}
        turn = [codex_event("task_started"),codex_message("user","First"),
                codex_message("assistant","thinking aloud","commentary"),
                codex_message("assistant","Final","final_answer"),codex_event("task_complete")]
        open_turn = [codex_event("task_started"),codex_message("user","Second"),
                     codex_message("assistant","Early answer","final_answer"),
                     {"type":"response_item","payload":{"type":"function_call"}}]
        write_rows(file,[meta,*turn,*open_turn])
        session = Session("codex",file)
        sid,_,state,turns,pending = read_session(session,{},())
        self.assertEqual(sid,"full-session-id")
        self.assertEqual(state["cwd"],"/workspace/project")
        self.assertEqual([t["answer"] for t in turns],["Final"])
        self.assertTrue(pending)
        self.assertEqual(state["offset"],sum(len((dump(r)+"\n").encode()) for r in [meta,*turn]))
        write_rows(file,[codex_message("assistant","Second final","final_answer"),
                         codex_event("task_complete")],True)
        _,_,next_state,next_turns,pending = read_session(session,state,())
        self.assertFalse(pending)
        self.assertEqual(next_state["cwd"],state["cwd"])
        self.assertEqual(next_turns[0]["answer"],"Second final")
        write_rows(file,[meta,*turn])  # truncate in place
        _,_,truncated,turns,_ = read_session(session,next_state,())
        self.assertEqual(turns,[])
        self.assertLess(truncated["offset"],next_state["offset"])
        file.rename(file.with_suffix(".previous"))
        write_rows(file,[meta,*turn])
        _,_,replacement,turns,_ = read_session(session,truncated,())
        self.assertNotEqual(replacement["inode"],truncated["inode"])
        self.assertEqual(turns,[])

    def test_exclusions_and_read_only_bot_mapping(self):
        write_rows(self.claude,claude_rows())
        for name, body, sidechain in (
            ("self",MARKER+"\nProcess",False),("retro","/bot-retro",False),
            ("agent-retro","<command-name>/agent-retro</command-name>",False),
            ("sidechain","A subagent",True),("bot-child","A bot relayed message",False),
            ("bot-prefix",'<bot_context readonly="true">\n</bot_context>',False),
            ("ordinary-t3","<t3_code_instructions>Instructions</t3_code_instructions>\n<user_request>Prefer the ordinary thread.</user_request>",False),
            ("envelope","# 任务 sample（交付物：代码 · 阶段：施工）\n\n## 派发时的工作区快照（脚本自动采集，以此为准）",False),
        ):
            write_rows(self.claude.with_name(name+".jsonl"),claude_rows(body,name,sidechain))
        codex = Path(self.config["codex_dir"])/"sessions"
        for name, source in (("delegated","exec"),("subagent",{"subagent":{}}),("ordinary","cli")):
            write_rows(codex/f"rollout-{name}.jsonl",[
                {"type":"session_meta","payload":{"id":name,"source":source}},
                codex_message("user","Normal text"),codex_message("assistant","Answer","final_answer")])
        writes = self.home/"state/delegate/runs/fixture-codex/events.jsonl"
        write_rows(writes,[{"type":"thread.started","thread_id":"delegated"}])
        write_rows(writes.parent.parent/"fixture-agy"/"events.jsonl",[{"conversation_id":"agy-dispatch"}])
        agy = self.root/"gemini/agy"
        for name in ("agy-unknown","agy-sub","agy-normal","agy-dispatch"):
            write_rows(agy/"brain"/name/".system_generated/logs/transcript.jsonl",[
                {"type":"USER_INPUT","source":"USER_EXPLICIT","content":"Regular user","created_at":TIME},
                {"type":"PLANNER_RESPONSE","status":"DONE","content":"Complete","created_at":TIME}])
        with closing(sqlite3.connect(agy/"conversation_summaries.db")) as db, db:
            db.execute("CREATE TABLE conversation_summaries (conversation_id,workspace_uris,nesting_depth,parent_conversation_id)")
            db.executemany("INSERT INTO conversation_summaries VALUES (?, '[]', ?, '')",
                           [("agy-unknown",None),("agy-sub",1),("agy-normal",0),("agy-dispatch",0)])
        t3 = self.root/"t3/userdata"
        (t3/"bots").mkdir(parents=True)
        with closing(sqlite3.connect(t3/"bots/bots.sqlite")) as db, db:
            db.execute("CREATE TABLE threads (thread_id)")
            db.execute("INSERT INTO threads VALUES ('worker')")
            db.execute("CREATE TABLE bots (work_thread_id,memory_thread_id,memory_state)")
        with closing(sqlite3.connect(t3/"statev2.sqlite")) as db, db:
            db.execute("CREATE TABLE orchestration_v2_projection_provider_threads (thread_id,provider,payload_json)")
            db.execute("INSERT INTO orchestration_v2_projection_provider_threads VALUES (?, ?, ?)",
                       ("worker","claudeAgent",dump({"nativeThreadRef":{"nativeId":"bot-child"}})))
            db.execute("CREATE TABLE orchestration_v2_projection_provider_session_bindings (thread_id)")
        t3_before = {p:p.read_bytes() for p in t3.rglob("*.sqlite")}
        with patch.dict(os.environ,self.env):
            counts, sessions, pending = collect(self.config,{}, {}, {}, NOW.timestamp()-86400,
                                                 datetime.now().timestamp(), [writes.parent.parent])
        for reason, count in (("memory",1),("retro",2),("claude-sidechain",1),("codex-subagent",1),
                              ("t3-bot",1),("t3-prefix",1),("dispatch",2),("dispatch-envelope",1),
                              ("agy-subagent",1),("agy-unknown",1)):
            self.assertEqual(counts[reason],count,reason)
        self.assertEqual({s["key"] for s in sessions},{"agy:agy-normal","codex:ordinary","claude:session-one","claude:ordinary-t3"})
        self.assertIn("agy:agy-unknown",pending)
        self.assertEqual({p:p.read_bytes() for p in t3_before},t3_before)

    def test_deleted_worktree_and_remote_alias(self):
        repo = self.root/"project"
        repo.mkdir()
        subprocess.run(["git","-C",str(repo),"init","-q"],check=True)
        state = {}
        old, _ = topic_for(str(repo),state,{})
        self.assertTrue(old)
        subprocess.run(["git","-C",str(repo),"remote","add","origin",
                        "git@short-alias:fork/project.git"],check=True)
        alias = {"known_repos":[str(repo)],"ssh_aliases":{"short-alias":"git.example.com"}}
        worktree = self.root/"deleted-checkout"
        marker = repo/".git/worktrees/deleted/gitdir"
        marker.parent.mkdir(parents=True)
        marker.write_text(str(worktree/".git")+"\n")
        new, inferred = topic_for(str(worktree),state,alias)
        self.assertEqual(inferred,str(repo))
        self.assertEqual((old, new), ("project", "fork-project"))
        self.assertEqual(state["topics"][old],new)
        self.assertEqual(topic_for(str(repo),state,alias)[0],new)
        subprocess.run(["git","-C",str(repo),"remote","set-url","origin",
                        "https://git.example.com/fork/project"],check=True)
        self.assertEqual(topic_for(str(repo),state,alias)[0],new)

    def test_project_names_stay_allocated_across_colliding_identities(self):
        state = {}

        def checkout(folder, remote=None):
            repo = self.root / folder / "My_Repo"
            repo.mkdir(parents=True)
            git = ["git", "-C", str(repo)]
            subprocess.run([*git, "init", "-q"], check=True)
            if remote:
                subprocess.run([*git, "remote", "add", "origin", remote], check=True)
            return str(repo)

        first = checkout("first", "https://example.com/team/My_Repo.git")
        second = checkout("second", "git@example.com:other/My_Repo.git")
        local = checkout("local")
        clone = checkout("clone", "git@example.com:team/My_Repo.git")
        self.assertEqual(topic_for(first, state, {})[0], "my-repo")
        self.assertEqual(topic_for(second, state, {})[0], "other-my-repo")
        local_name = topic_for(local, state, {})[0]
        self.assertRegex(local_name, r"^my-repo-[0-9a-f]{8}$")
        reloaded = json.loads(dump(state))
        self.assertEqual(topic_for(clone, reloaded, {})[0], "my-repo")
        self.assertEqual(topic_for(local, reloaded, {})[0], local_name)
        self.assertEqual(topic_for(second, reloaded, {})[0], "other-my-repo")

    def test_no_memory_marker_excludes_descendants_and_clears_pending(self):
        workspace = self.root / "work"
        eval_root = workspace / "eval-suite"
        eval_sub = eval_root / "case-1"
        normal = workspace / "real-app"
        eval_sub.mkdir(parents=True)
        normal.mkdir(parents=True)
        (eval_root / ".no-memory").write_text("")

        eval_rows = claude_rows("You are Ops, a bot.", sid="eval-session")
        eval_rows[0]["cwd"] = str(eval_sub)
        normal_rows = claude_rows("Prefer concise summaries.", sid="real-session")
        normal_rows[0]["cwd"] = str(normal)
        eval_file = Path(self.config["claude_dir"]) / "projects" / "eval" / "eval.jsonl"
        normal_file = Path(self.config["claude_dir"]) / "projects" / "real" / "real.jsonl"
        write_rows(eval_file, eval_rows)
        write_rows(normal_file, normal_rows)

        config = {**self.config, "exclude_cwd_globs": []}
        pending = {"claude:eval-session": {"key": "claude:eval-session", "path": str(eval_file),
                                           "first": 0.0, "reason": "session-limit", "since": 0.0}}
        with patch.dict(os.environ, {"GEMINI_HOME": str(self.root / "gemini"), "AGY_BRAIN_DIRS": "",
                                     "T3_USERDATA": "", "T3CODE_HOME": str(self.root / "t3")}):
            counts, sessions, next_pending = collect(
                config, {}, pending, {}, 0.0, (NOW + timedelta(hours=2)).timestamp(), [],
            )
        self.assertEqual(counts["no-memory"], 1)
        self.assertEqual({s["key"] for s in sessions}, {"claude:real-session"})
        self.assertNotIn("claude:eval-session", next_pending)

    def test_agy_discovery_uses_configured_t3_and_legacy_summaries(self):
        userdata = self.root / "configured-t3"
        brain = userdata / "providers/antigravity/profile/antigravity-acp/brain"
        cwd = self.root / "workspace"
        for sid in ("root", "unknown", "missing"):
            write_rows(brain / sid / ".system_generated/logs/transcript.jsonl", [
                {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Prefer concise answers."},
                {"type": "PLANNER_RESPONSE", "status": "DONE", "content": "Understood."},
            ])
        with closing(sqlite3.connect(brain.parent / "conversation_summaries.db")) as db, db:
            db.execute("CREATE TABLE conversation_summaries (conversation_id, workspace_uris, nesting_depth)")
            db.executemany("INSERT INTO conversation_summaries VALUES (?, ?, ?)", [
                ("root", dump(["file://host", cwd.as_uri()]), 0),
                ("unknown", "[]", None),
            ])
        other = self.root / "environment-t3"
        write_rows(other / "providers/antigravity/profile/antigravity-acp/brain/other/"
                   ".system_generated/logs/transcript.jsonl", [])
        config = {**self.config, "t3_userdata": str(userdata)}
        with patch.dict(os.environ, {**self.env, "T3_USERDATA": str(other)}):
            t3_path, configured = t3_userdata_path(config)
            sessions = {session.id: session for session in discover(config, t3_path)}
        self.assertTrue(configured)
        self.assertEqual(set(sessions), {"root", "unknown", "missing"})
        self.assertEqual((sessions["root"].cwd, sessions["root"].depth), (str(cwd), 0))
        for sid in ("unknown", "missing"):
            self.assertEqual(read_session(sessions[sid], {}, ())[1], "agy-unknown")

    def test_dispatch_ids_require_claude_provenance_across_roots(self):
        first = self.root / "dispatch-one"
        second = self.root / "dispatch-two"
        write_rows(first / "run-with-meta" / "events.jsonl", [{"session_id": "from-meta"}])
        (first / "run-with-meta" / "meta").write_text("backend=claude\n")
        write_rows(second / "run-claude-fallback" / "events.jsonl", [{"session_id": "from-name"}])
        write_rows(second / "run-codex" / "events.jsonl", [{"session_id": "without-claude-provenance"}])
        self.assertEqual(dispatch_ids([first, second]), {
            ("claude", "from-meta"), ("claude", "from-name"),
        })

    def test_t3_bot_provider_mapping_ignores_non_native_providers(self):
        def make_t3(name, threads, provider_rows):
            t3 = self.root / name
            (t3 / "bots").mkdir(parents=True)
            with closing(sqlite3.connect(t3 / "bots/bots.sqlite")) as db, db:
                db.execute("CREATE TABLE threads (thread_id)")
                db.executemany("INSERT INTO threads VALUES (?)", [(tid,) for tid in threads])
                db.execute("CREATE TABLE bots (work_thread_id,memory_thread_id,memory_state)")
            with closing(sqlite3.connect(t3 / "statev2.sqlite")) as db, db:
                db.execute("CREATE TABLE orchestration_v2_projection_provider_threads (thread_id,provider,payload_json)")
                db.executemany(
                    "INSERT INTO orchestration_v2_projection_provider_threads VALUES (?, ?, ?)",
                    [(tid, provider, dump(payload)) for tid, provider, payload in provider_rows],
                )
                db.execute("CREATE TABLE orchestration_v2_projection_provider_session_bindings (thread_id)")
            return t3

        t3 = make_t3("t3-ok", ["bot-acp", "bot-claude"], [
            ("bot-acp", "acpRegistry_dsh", {"nativeThreadRef": {"nativeId": "acp-native-1"}}),
            ("bot-claude", "claudeAgent", {"nativeThreadRef": {"nativeId": "claude-native-1"}}),
        ])
        bots = BotSessions(t3, True)
        self.assertTrue(bots.reliable)
        self.assertEqual(bots.native, {("claude", "claude-native-1")})
        self.assertEqual(bots.classify("claude", "claude-native-1", "/work/app"), "t3-bot")
        self.assertEqual(bots.classify("agy", "acp-native-1", "/work/app"), "")

        bad_root = make_t3("t3-bad-missing-native", ["bot-bad"], [
            ("bot-bad", "antigravity", {"nativeThreadRef": {}}),
        ])
        with self.assertRaises(MemoryError):
            BotSessions(bad_root, True)

    def test_inaccessible_repo_paths_do_not_crash_with_permission_error(self):
        live = self.root / "live-repo"
        live.mkdir()
        subprocess.run(["git", "-C", str(live), "init", "-q"], check=True)
        blocked_prefix = "/inaccessible-home"
        blocked_repo = f"{blocked_prefix}/proj"

        orig_is_dir = Path.is_dir
        orig_exists = Path.exists
        orig_resolve = Path.resolve
        orig_glob = Path.glob

        def guard(fn):
            def wrapped(p, *args, **kwargs):
                if str(p).startswith(blocked_prefix):
                    raise PermissionError(13, "Permission denied", str(p))
                return fn(p, *args, **kwargs)
            return wrapped

        live_repo.cache_clear()
        self.addCleanup(live_repo.cache_clear)
        with (patch.object(Path, "is_dir", guard(orig_is_dir)),
              patch.object(Path, "exists", guard(orig_exists)),
              patch.object(Path, "resolve", guard(orig_resolve)),
              patch.object(Path, "glob", guard(orig_glob))):
            self.assertEqual(path(blocked_repo), Path(blocked_repo))
            self.assertEqual(live_repo(blocked_repo), ("", ""))
            self.assertEqual(repo_context(blocked_repo, self.config), {})
            self.assertFalse(excluded_cwd(blocked_repo, ["/tmp"]))
            # R1: inaccessible cwd cannot prove .no-memory is absent -> must defer as unreadable.
            self.assertEqual(no_memory_status(blocked_repo), "unreadable")
            blocked_rows = claude_rows("Secret eval instruction.", sid="blocked-cwd-session")
            blocked_rows[0]["cwd"] = blocked_repo
            write_rows(self.claude.with_name("blocked.jsonl"), blocked_rows)
            with patch.dict(os.environ, self.env):
                counts, sessions, pending = collect(
                    self.config, {}, {}, {}, 0.0, (NOW + timedelta(hours=2)).timestamp(), [],
                )
            self.assertEqual(counts["unreadable"], 1)
            self.assertEqual(sessions, [])
            self.assertEqual(pending["claude:blocked-cwd-session"]["reason"], "unreadable")

            # R2: inaccessible known repo keeps its existing project key without retargeting aliases.
            state = {"keys": {blocked_repo: "proj", str(live): "proj"}, "paths": {blocked_repo: blocked_repo}}
            self.assertEqual(topic_for(blocked_repo, state, self.config), ("proj", blocked_repo))
            self.assertNotIn("topics", state)
            self.assertEqual(state["keys"][blocked_repo], "proj")
            repos, _ = known_repos({".state/aliases.json": dump(state)}, self.config)
            self.assertEqual(repos, {"proj": str(live)})
            bots = BotSessions(self.root / "t3-none", False)
            bots.active = True
            self.assertEqual(bots.classify("claude", "user-1", blocked_repo), "")


if __name__ == "__main__":
    unittest.main()
