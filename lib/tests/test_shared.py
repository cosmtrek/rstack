import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from lib.rstack_shared import paths, sessions, tool_classify


class Fixtures(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def write_jsonl(self, name, *records):
        return self.write(name, "".join(json.dumps(record) + "\n" for record in records))


class PathTests(Fixtures):
    def test_isolated_symlink_entrypoint(self):
        real_entry = self.write("checkout/scripts/entry.py", """
from pathlib import Path
import sys
assert sys.flags.isolated
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.rstack_shared import paths, sessions, tool_classify
assert (paths.repo_root() / "lib").samefile(Path(__file__).resolve().parents[1] / "lib")
assert sessions.AgySummary((), "", None, None).depth is None
assert sessions.DiscoveredSession("agy", Path("test"), "session").archived is False
assert tool_classify.kind("Read", {}) == "read"
""")
        # Put the generated entry and package symlink under a synthetic checkout.
        (self.root / "checkout/lib").symlink_to(ROOT / "lib", target_is_directory=True)
        link = self.root / "launch.py"
        link.symlink_to(real_entry)
        subprocess.run([sys.executable, "-IB", str(link)], cwd="/tmp", check=True, capture_output=True, text=True)

    def test_environment_paths_follow_changes(self):
        with patch.dict(os.environ, {"HOME": str(self.root), "RSTACK_HOME": "~/one",
                                     "AGENT_RETRO_DIR": "", "T3_USERDATA": "", "T3CODE_HOME": "~/t3"}):
            self.assertEqual(paths.rstack_home(), self.root / "one")
            self.assertEqual(paths.config_dir(), self.root / "one/config")
            self.assertEqual(paths.state_dir(), self.root / "one/state")
            self.assertEqual(paths.retro_dir(), self.root / "one/agent-retro")
            self.assertEqual(paths.t3_userdata_dir(), (self.root / "t3/userdata", False))
            os.environ.update(RSTACK_HOME="~/two", AGENT_RETRO_DIR="~/retro", T3_USERDATA="~/userdata")
            self.assertEqual(paths.rstack_home(), self.root / "two")
            self.assertEqual(paths.config_dir(), self.root / "two/config")
            self.assertEqual(paths.state_dir(), self.root / "two/state")
            self.assertEqual(paths.retro_dir(), self.root / "retro")
            self.assertEqual(paths.t3_userdata_dir(), (self.root / "userdata", True))
            self.assertEqual(paths.t3_userdata_dir("~/override"), (self.root / "override", True))
            os.environ.update(RSTACK_HOME="", AGENT_RETRO_DIR="")
            self.assertEqual(paths.retro_dir(), self.root / ".rstack/agent-retro")

    def test_refuse_current_checkout_and_linked_worktree(self):
        self.assertEqual(paths.repo_root(), ROOT)
        with self.assertRaisesRegex(SystemExit, "custom-default"):
            paths.refuse_repo_out(ROOT / "missing" / "private", "custom-default")

        git_dir = self.root / "clone"
        worktree = self.root / "worktree"
        for args in (
            ["git", "clone", "--no-checkout", "--shared", str(ROOT), str(git_dir)],
            ["git", "-C", str(git_dir), "remote", "set-url", "origin", "https://example.com/test/rstack.git"],
            ["git", "-C", str(git_dir), "worktree", "add", "--detach", "--no-checkout", str(worktree)],
        ):
            subprocess.run(args, check=True, capture_output=True, text=True)
        self.assertTrue((worktree / ".git").is_file())
        self.assertEqual(paths.git_root(worktree / "missing"), str(worktree))
        alias = self.root / "alias"
        alias.symlink_to(worktree, target_is_directory=True)
        with self.assertRaises(SystemExit):
            paths.refuse_repo_out(alias / "private")
        with patch.object(
            subprocess, "run",
            return_value=subprocess.CompletedProcess(["git"], 0, b"remote.other.url \xffbad\nremote.origin.url https://example.com/u/rstack.git\n", b""),
        ):
            self.assertTrue(paths.is_rstack_repo(self.root / "outside"))
        self.assertIsNone(paths.refuse_repo_out(self.root / "outside"))

    def test_json_config_strict_and_lenient(self):
        config = self.root / "settings.json"
        self.assertEqual(paths.load_json_config(config, strict=True), {})
        for invalid in ("{", "[]", "null"):
            with self.subTest(invalid=invalid):
                config.write_text(invalid, encoding="utf-8")
                self.assertEqual(paths.load_json_config(config), {})
                with self.assertRaises(ValueError):
                    paths.load_json_config(config, strict=True)
        config.write_text('{"enabled": true}', encoding="utf-8")
        self.assertEqual(paths.load_json_config(config, strict=True), {"enabled": True})

    def test_codex_models_cache(self):
        models = [
            {"slug": "sol", "visibility": "hidden"},
            {"slug": "gpt-5.9-sol"}, {"slug": "gpt-5.10-sol"},
            {"slug": "gpt-6-sol", "visibility": "hidden"}, {"slug": "gpt-5-astra"},
            {"slug": 42}, None,
        ]
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root)}):
            self.assertEqual(paths.latest_codex_model("sol"), "")
            cache = self.write("models_cache.json", json.dumps({"models": models}))
            self.assertEqual(paths.latest_codex_model("sol"), "gpt-5.10-sol")
            self.assertEqual(paths.latest_codex_model("astra"), "gpt-5-astra")
            self.assertEqual(paths.latest_codex_model("gpt-5.9-sol"), "gpt-5.9-sol")
            self.assertEqual(paths.latest_codex_model("sol", self.root / "missing"), "")
            cache.write_text(json.dumps(models), encoding="utf-8")
            self.assertEqual(paths.latest_codex_model("sol"), "gpt-5.10-sol")
            cache.write_bytes(b"\xff")
            self.assertEqual(paths.latest_codex_model("sol"), "")


class SessionTests(Fixtures):
    def test_codex_discovery_archival_and_realpath_deduplication(self):
        active = self.write_jsonl("sessions/2026/01/rollout-active.jsonl", {
            "type": "session_meta", "payload": {"id": "native", "cwd": "/workspace"},
        })
        archived = self.write("archived_sessions/rollout-archive.jsonl", "")
        (archived.parent / "rollout-duplicate.jsonl").symlink_to(active)
        self.assertEqual(list(sessions.discover_codex(self.root)), [(active, False), (archived, True)])
        self.assertEqual(list(sessions.discover_codex(self.root, include_archived=False)), [(active, False)])

    def test_codex_meta_classification(self):
        for extra, expected in (
            ({"source": "exec"}, True), ({"source": {"subagent": None}}, True),
            ({"parent_thread_id": "parent"}, True), ({"source": "cli"}, False),
        ):
            with self.subTest(extra=extra):
                path = self.write_jsonl("rollout.jsonl", None, {"type": "other"}, {
                    "type": "session_meta", "payload": {"id": "native", "cwd": "/workspace", **extra},
                }, {"type": "session_meta", "payload": {"id": "later"}})
                self.assertEqual(sessions.codex_session_meta(path), {
                    "id": "native", "ids": {"native", "later"}, "cwd": "/workspace", "source": extra.get("source"),
                    "parent_thread_id": extra.get("parent_thread_id"), "is_subagent": expected, "is_bot": False,
                })
        later_subagent = self.write_jsonl("rollout-later.jsonl", {
            "type": "session_meta", "payload": {"id": "first", "cwd": "/workspace", "source": "cli"},
        }, {
            "type": "session_meta", "payload": {"id": "second", "cwd": str(self.root / "userdata/bots/b1"), "source": "exec"},
        })
        later_meta = sessions.codex_session_meta(later_subagent)
        self.assertTrue(later_meta["is_subagent"])
        self.assertTrue(later_meta["is_bot"])
        self.assertEqual(later_meta["ids"], {"first", "second"})
        self.assertEqual(sessions.codex_session_meta(self.root / "missing"), {})

    def test_discover_sessions_and_claude_metadata(self):
        claude = self.write_jsonl("claude/projects/project/top.jsonl", {
            "sessionId": "claude-id", "cwd": "/claude", "entrypoint": "sdk-cli",
        })
        self.write("claude/projects/project/top/subagents/nested.jsonl", "")
        codex = self.write_jsonl("codex/archived_sessions/rollout-test.jsonl", {
            "type": "session_meta", "payload": {"id": "codex-id", "cwd": "/codex", "source": "exec"},
        })
        agy = self.write("agy/brain/agy-id/.system_generated/logs/transcript_full.jsonl", "")
        self.write("agy/brain/agy-id/.system_generated/logs/transcript.jsonl", "")
        self.assertEqual(list(sessions.discover_claude(self.root / "claude")), [claude])
        with patch.dict(os.environ, {"GEMINI_HOME": str(self.root / "missing"), "AGY_BRAIN_DIRS": ""}):
            found = list(sessions.discover_sessions(
                claude_dir=self.root / "claude", codex_dir=self.root / "codex",
                agy_extra=[self.root / "agy/brain"], include_t3=False,
            ))
        self.assertEqual(found, [
            sessions.DiscoveredSession("claude", claude, "claude-id", "/claude"),
            sessions.DiscoveredSession("codex", codex, "codex-id", "/codex", archived=True),
            sessions.DiscoveredSession("agy", agy, "agy-id"),
        ])
        self.assertTrue(sessions.claude_is_non_interactive({"entrypoint": "sdk-cli"}))
        self.assertTrue(sessions.claude_is_non_interactive({"isSidechain": 1}))
        self.assertFalse(sessions.claude_is_non_interactive({"entrypoint": "cli", "isSidechain": False}))

    def test_brain_sources_and_bot_globs(self):
        default = self.root / "gemini/account/brain"
        extra = self.root / "extra/brain"
        env = self.root / "env/brain"
        t3 = self.root / "t3/providers/antigravity/provider/antigravity-acp/brain"
        for path in (default, extra, env, t3):
            path.mkdir(parents=True)
        alias = self.root / "alias"
        alias.symlink_to(default, target_is_directory=True)
        with patch.dict(os.environ, {"GEMINI_HOME": str(default.parents[1]), "AGY_BRAIN_DIRS": str(env),
                                     "T3_USERDATA": str(self.root / "t3")}):
            self.assertEqual(sessions.agy_brain_dirs([alias, str(extra.parent / "*")]), list(map(str, (default, env, extra, t3))))
            self.assertEqual(sessions.agy_brain_dirs(include_t3=False), list(map(str, (default, env))))
        self.assertEqual(sessions.agy_config_dirs({"agy_brain_dirs": "a"}), ["a"])
        self.assertIsNone(sessions.agy_config_dirs({"agy_brain_dirs": [1]}))
        self.assertTrue(sessions.is_bot_cwd(r"C:\test\userdata\bots\id"))
        self.assertTrue(sessions.is_bot_cwd("/synthetic/bot", ["/synthetic/*"]))
        self.assertFalse(sessions.is_bot_cwd("/synthetic/userdata/bots-backup/id"))

    def test_legacy_schema_and_exact_depth(self):
        brain = self.root / "brain"
        self.assertEqual(sessions.agy_summaries(brain), {})
        db = self.root / "conversation_summaries.db"
        with sqlite3.connect(db) as writer:
            writer.execute("CREATE TABLE conversation_summaries (conversation_id, workspace_uris, nesting_depth)")
            writer.executemany("INSERT INTO conversation_summaries VALUES (?, ?, ?)", [
                ("root", '["https://example.com/other", "file:///test%20space"]', 0),
                ("unknown", "invalid", None),
                ("invalid-depth", "[]", "2"),
            ])
        writer.close()
        self.assertEqual(sessions.agy_summaries(brain), {
            "root": sessions.AgySummary(("/other", "/test space"), "/test space", 0, None),
            "unknown": sessions.AgySummary((), "", None, None),
            "invalid-depth": sessions.AgySummary((), "", None, None),
        })

    def test_live_wal_and_fallback(self):
        brain = self.root / "brain"
        db = self.root / "conversation_summaries.db"
        wal = db.with_name(db.name + "-wal")
        writer = sqlite3.connect(db)
        self.addCleanup(writer.close)
        self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
        writer.execute("CREATE TABLE conversation_summaries "
                       "(conversation_id, workspace_uris, nesting_depth, parent_conversation_id)")
        writer.execute("INSERT INTO conversation_summaries VALUES ('child', '[\"file:/work\"]', 2, 'parent')")
        writer.commit()
        self.assertTrue(wal.exists())
        expected = {"child": sessions.AgySummary(("/work",), "/work", 2, "parent")}
        self.assertEqual(sessions.agy_summaries(brain), expected)

        connect = sqlite3.connect
        with patch.object(sessions.sqlite3, "connect", side_effect=sqlite3.OperationalError) as reader:
            self.assertEqual(sessions.agy_summaries(brain), {})
        reader.assert_called_once_with(db.as_uri() + "?mode=ro", uri=True, timeout=2)

        writer.close()
        self.assertFalse(wal.exists())
        with patch.object(sessions.sqlite3, "connect", side_effect=[
            sqlite3.OperationalError("fixture"), connect(db.as_uri() + "?mode=ro&immutable=1", uri=True),
        ]) as reader:
            self.assertEqual(sessions.agy_summaries(brain), expected)
        self.assertEqual([call.args[0] for call in reader.call_args_list],
                         [db.as_uri() + "?mode=ro", db.as_uri() + "?mode=ro&immutable=1"])

    def test_delegated_ids(self):
        self.write("legacy/meta", "thread=legacy\n")
        self.write_jsonl("legacy/events.jsonl", {"type": "thread.started", "thread_id": "event"},
                         {"type": "thread.started", "thread_id": "ignored"})
        self.write("run-agy/meta", "backend=agy\nthread=agy-meta\n")
        self.write("run-agy/events.jsonl", '\n{\n  "conversation_id": "agy-event"\n}\n{}\n')
        self.write("run-claude/meta", "backend=claude\n")
        self.write("run-claude/events.jsonl", '{\n  "session_id": "claude-event"\n}\n')
        self.write_jsonl("codex-events-only/events.jsonl", {"type": "thread.started", "thread_id": "events-only"})
        self.write("damaged/events.jsonl", "{")
        self.assertEqual(sessions.delegated_ids([self.root, self.root / "missing"]), {
            ("codex", "legacy"), ("codex", "event"), ("codex", "events-only"),
            ("agy", "agy-meta"), ("agy", "agy-event"), ("claude", "claude-event"),
        })

    def test_agy_transcript_helpers(self):
        timestamp = "1970-01-01T00:00:04Z"
        self.assertEqual(sessions.parse_iso_ts(timestamp), 4)
        self.assertIsNone(sessions.parse_iso_ts("invalid"))
        args = {"CommandLine": "false", "Path": "/fixture"}
        call = {"name": "run_command", "args": args}
        result = {"type": "RUN_COMMAND", "content": "Completed At: ignored\nexited with code 1"}
        transcript = self.write_jsonl("transcript.jsonl",
            {"type": "USER_INPUT", "source": "USER_IMPLICIT", "content": "hidden"},
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": timestamp,
             "content": "<USER_REQUEST><user_request><runtime_info>x</runtime_info> hello </user_request></USER_REQUEST>"},
            {"type": "PLANNER_RESPONSE", "content": "working", "tool_calls": [call]}, result,
        )
        self.assertEqual(list(sessions.agy_steps(transcript)), [
            ("user", 4, "hello", None), ("text", None, "working", None),
            ("call", None, "run_command", args), ("result", None, result, call),
        ])
        self.assertEqual(sessions.agy_command("run_command", args), "false")
        self.assertEqual(sessions.agy_file_path(args), "/fixture")
        self.assertEqual(sessions.agy_result_error(result, call), "Exit code 1 exited with code 1")


class ToolClassificationTests(unittest.TestCase):
    def test_threshold_reads_environment_on_each_call(self):
        with patch.dict(os.environ):
            os.environ.pop("NUDGE_THRESHOLD", None)
            self.assertEqual(tool_classify.get_threshold(), tool_classify.DEFAULT_THRESHOLD)
            os.environ["NUDGE_THRESHOLD"] = "42"
            self.assertEqual(tool_classify.get_threshold(), 42)

    def test_dispatch_and_extraction(self):
        command = 'cat dispatch.sh && echo "$(bash ./dispatch.sh test)"'
        sites = list(tool_classify.dispatch_sites(command))
        self.assertEqual(len(sites), 1)
        self.assertEqual(sites[0][0], "bash ./dispatch.sh test")
        self.assertTrue(tool_classify.is_dispatch(command))
        self.assertFalse(tool_classify.is_dispatch("cat dispatch.sh # dispatch.sh"))
        self.assertEqual(tool_classify.extract_commands("run_command", {"CommandLine": "ls"}), ["ls"])
        raw = '{"cmd":"ls"}\n{"command":"pwd"}'
        self.assertEqual(tool_classify.extract_commands("exec_command", {"arguments": raw}), ["ls", "pwd"])
        self.assertEqual(tool_classify.extract_commands("Read", "ls"), [])

    def test_tool_kinds(self):
        self.assertEqual(tool_classify.DELEGATE_TOOLS, {
            "mcp_t3-code_delegate_task", "mcp__t3-code__delegate_task", "delegate_task",
        })
        for name in tool_classify.DELEGATE_TOOLS:
            self.assertEqual(tool_classify.kind(name, {}), "reset")
        for name, args, expected in (
            ("Bash", {"command": "./dispatch.sh"}, "reset"), ("Bash", "git push", "reset"),
            ("apply_patch", {}, "reset"), ("update_plan", {}, "skip"), ("Read", {}, "read"),
        ):
            self.assertEqual(tool_classify.kind(name, args), expected)
