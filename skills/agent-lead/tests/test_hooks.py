"""hooks 安装与跨端发现的回归测试：python3 -IB -m unittest discover -s skills/agent-lead/tests"""
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

sys.dont_write_bytecode = True
HOOKS_DIR = Path(__file__).resolve().parents[3] / "hooks"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, HOOKS_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


install_hooks = _load("install_hooks")

guard = _load("pretool_guard")
nudge = _load("posttool_delegate_nudge")
timing_spec = importlib.util.spec_from_file_location(
    "timing", Path(__file__).resolve().parents[1] / "scripts" / "timing.py"
)
timing = importlib.util.module_from_spec(timing_spec)
timing_spec.loader.exec_module(timing)


class GuardTests(unittest.TestCase):
    def test_default_rules_only_protect_force_push_to_main_or_master(self):
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as home, patch.object(guard, "RSTACK_HOME", home), \
                patch.dict(os.environ, {"RSTACK_RULES": ""}), redirect_stderr(err):
            rules = guard.load_rules()
        self.assertEqual(err.getvalue(), "")
        self.assertEqual([rule["id"] for rule in rules], ["force-push-main"])
        for branch in ("main", "master"):
            self.assertIs(guard.matched_rule(f"git push --force origin {branch}", rules), rules[0])
        self.assertIsNone(guard.matched_rule("mycli config update --env prod", rules))

    def test_bad_private_config_warns_and_falls_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as home:
            path = Path(home) / "rules.json"
            with patch.dict(os.environ, {"RSTACK_RULES": str(path)}):
                for raw in (b'{', b'\xff', b'{"rules": null}', b'{}'):
                    with self.subTest(raw=raw), redirect_stderr(io.StringIO()) as err:
                        path.write_bytes(raw)
                        self.assertIs(guard.load_rules(), guard.DEFAULT_RULES)
                        self.assertIn("using defaults", err.getvalue())
                with patch("builtins.open", side_effect=PermissionError), \
                        redirect_stderr(io.StringIO()) as err:
                    self.assertIs(guard.load_rules(), guard.DEFAULT_RULES)
                    self.assertIn("using defaults", err.getvalue())

    def test_empty_or_partially_invalid_private_lists_replace_defaults(self):
        valid = {"id": "test", "pattern": "example", "decision": "ask", "reason": "test"}
        with tempfile.TemporaryDirectory() as home:
            path = Path(home) / "rules.json"
            with patch.dict(os.environ, {"RSTACK_RULES": str(path)}), redirect_stderr(io.StringIO()) as err:
                for data, expected in (
                    ([], []), ({"rules": []}, []),
                    ({"rules": [None, dict(valid, pattern="["), valid]}, [valid]),
                ):
                    with self.subTest(data=data):
                        path.write_text(json.dumps(data), encoding="utf-8")
                        self.assertEqual(guard.load_rules(), expected)
            self.assertEqual(err.getvalue(), "")

    def test_override_requires_a_trailing_shell_comment(self):
        for cmd in (
            "echo ok # confirmed-by-user",
            "echo '# ordinary text' # confirmed-by-user  \n\t\n",
            "echo ok\n  # confirmed-by-user",
            "echo ${#var} # confirmed-by-user",
            'echo "${#items[@]}" # confirmed-by-user',
            "cat <<'END-OF-INPUT'\nquoted 'text\nEND-OF-INPUT\n# confirmed-by-user",
            "cat <<-FIRST <<'SECOND'\n\tFIRST\n# confirmed-by-user\nSECOND\n# confirmed-by-user",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(guard.has_user_override(cmd))
        for cmd in (
            'echo "# confirmed-by-user"',
            "git commit -m '# confirmed-by-user' && echo next",
            'printf "%s\n# confirmed-by-user',
            "printf '%s\n# confirmed-by-user",
            "echo ok # confirmed-by-user\necho next",
            "echo ok # earlier comment # confirmed-by-user",
            "echo ok # confirmed-by-user extra",
            r"echo ok \# confirmed-by-user",
            r"echo word\ # confirmed-by-user",
            "echo word\\\n# confirmed-by-user",
            "echo word# confirmed-by-user",
            "cat <<'EOF'\n# confirmed-by-user\nEOF",
            "cat <<'END-OF-INPUT'\n# confirmed-by-user",
            "cat <<FIRST <<SECOND\nFIRST\n# confirmed-by-user",
            "cat <<EOF\nbody\\\nEOF\n# confirmed-by-user",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(guard.has_user_override(cmd))

    def test_guard_logs_confirmation_and_selftest_as_before(self):
        cmd = "false && git push --force origin main"
        for suffix, decision, selftest in (
            ("  # retro-selftest", "ask", True),
            (' -o "# confirmed-by-user"', "ask", False),
            (" # confirmed-by-user", "allow-override", False),
        ):
            event = {"tool_name": "Bash", "tool_input": {"command": cmd + suffix}, "session_id": "test"}
            out = io.StringIO()
            with self.subTest(suffix=suffix), patch.object(sys, "argv", ["pretool_guard.py"]), \
                    patch.object(sys, "stdin", io.StringIO(json.dumps(event))), redirect_stdout(out), \
                    patch.object(guard, "load_rules", return_value=guard.DEFAULT_RULES), \
                    patch.object(guard, "log") as log:
                guard.main()
                entry, = log.call_args.args
                self.assertEqual(entry["decision"], decision)
                self.assertIs(entry["selftest"], selftest)
                if decision == "ask":
                    self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"], "ask")
                else:
                    self.assertEqual(out.getvalue(), "")

    def test_quoted_command_substitutions_are_inspected_recursively(self):
        rule = guard.DEFAULT_RULES[0]
        for cmd in (
            'result="$(git push --force origin main)"',
            'result="$(echo "$(git push --force origin "main")")"',
            'result="$(printf "%s" ")"; git push --force origin main)"',
        ):
            with self.subTest(cmd=cmd):
                self.assertIs(guard.matched_rule(cmd, [rule]), rule)
        for cmd in (
            "result='$(git push --force origin main)'",
            'result="text ; git push --force origin main"',
            r'result="\$(git push --force origin main)"',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(guard.matched_rule(cmd, [rule]))
        parallel = {"pattern": r"make\s+-j\$\(\s*getconf\s+_NPROCESSORS_ONLN\s*\)"}
        self.assertIs(guard.matched_rule('make -j"$(getconf _NPROCESSORS_ONLN)"', [parallel]), parallel)

    def test_redirection_operands_are_not_help_arguments(self):
        rule = guard.DEFAULT_RULES[0]
        cmd = "git push --force origin main"
        for suffix in (" > --help", " 2>--help", " &> -h", " < --help", ' > "--help"'):
            with self.subTest(suffix=suffix):
                self.assertIs(guard.matched_rule(cmd + suffix, [rule]), rule)
        for help_call in (f"{cmd} --help", f"({cmd} -h)", f"{cmd} > --help -h",
                          f'{cmd} --branch x "--help" 2>--help'):
            with self.subTest(help_call=help_call):
                self.assertIsNone(guard.matched_rule(help_call, [rule]))

    def test_quoted_literals_preserve_arguments_without_creating_commands(self):
        rules = [
            {"pattern": r"(?:bash\s+)?(?:\S*/)?build\.sh\b"},
            {"pattern": r"config-cli\s+create\b(?=[^\n;&|]*--env[ =]prod\b)"},
        ]
        for cmd in (r"rg -n 'runtime/build\.sh|build.sh' src", 'grep "foo;&|(build.sh" src',
                    "cat <<'EOF'\n| build.sh\nEOF"):
            with self.subTest(cmd=cmd):
                self.assertIsNone(guard.matched_rule(cmd, rules))
        self.assertIs(guard.matched_rule('bash "work dir/build.sh"', rules), rules[0])
        self.assertIs(guard.matched_rule('config-cli create --env "prod"', rules), rules[1])

    def test_help_applies_to_one_command(self):
        rule = {"pattern": r"deploy-cli\s+release\s+dev-task\s+prepare\b"}
        cmd = "deploy-cli release dev-task prepare"
        for suffix in (" -h", ' --branch x "--help"'):
            self.assertIsNone(guard.matched_rule(cmd + suffix, [rule]))
        for suffix in ("; echo --help", " -- --help", " # --help", ' --branch "x --help"'):
            self.assertIs(guard.matched_rule(cmd + suffix, [rule]), rule)
        self.assertIs(guard.matched_rule(f"{cmd} --help; {cmd}", [rule]), rule)
        self.assertIsNone(guard.matched_rule(f"({cmd} --help)", [rule]))

    def test_double_quoted_nproc_still_expands(self):
        rule = {"pattern": r"make\s+-j\$\(\s*nproc\s*\)"}
        self.assertIs(guard.matched_rule('make -j"$(nproc)"', [rule]), rule)
        self.assertIsNone(guard.matched_rule("make -j'$(nproc)'", [rule]))


    def test_backslash_continuation_arguments_do_not_trigger_command_rules(self):
        rules = [
            {"id": "local-build-sh", "pattern": r"(?:(?:bash|sh)\s+)?(?:\S*/)?build\.sh\b"},
            {"id": "local-ci-full", "pattern": r"(?:(?:bash|sh)\s+)?(?:\S*/)?scripts/ci\.sh\s+full\b"},
        ]
        for cmd in (
            "git -C /repo log origin/main -- \\\n  .codebase/pipelines/ci-go.yaml \\\n  app/build.sh",
            "ls -la \\\r\n  app/build.sh",
            "echo ok # ; bash app/build.sh",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(guard.matched_rule(cmd, rules))

    def test_backslash_continuation_cannot_bypass_real_commands_or_comments(self):
        build_rule = {"id": "local-build-sh", "pattern": r"(?:(?:bash|sh)\s+)?(?:\S*/)?build\.sh\b"}
        config_rule = {"id": "prod-config-create", "pattern": r"config-cli\s+config\s+create\b(?=[^\n;&|]*--env[ =]prod\b)"}
        nproc_rule = {"id": "parallel-nproc", "pattern": r"[^\n;&|]*-j\s*\$\(\s*nproc\s*\)"}

        for cmd, rule in (
            ("bash \\\n  app/build.sh", build_rule),
            ("bash app/bui\\\nld.sh", build_rule),
            ('bash "app/bui\\\nld.sh"', build_rule),
            ("echo ok \\\\\nbash app/build.sh", build_rule),
            ("echo ok # trailing slash \\\nbash app/build.sh", build_rule),
            ("config-cli config create \\\n  example.app foo \\\n  --env prod", config_rule),
            ("make \\\n  -j$(nproc)", nproc_rule),
        ):
            with self.subTest(cmd=cmd):
                self.assertIs(guard.matched_rule(cmd, [rule]), rule)

    def test_help_flag_on_continuation_line_exempts_command(self):
        rule = {"id": "preflight", "pattern": r"deploy-cli\s+release\s+dev-task\s+prepare\b"}
        self.assertIsNone(guard.matched_rule("deploy-cli release dev-task prepare \\\n  --help", [rule]))

    def test_exempt_help_false_blocks_npx_even_with_help_flag(self):
        rule = {
            "id": "example-cli-blocked",
            "exempt_help": False,
            "pattern": r"npx\b(?=[^\n;&|]*@example/cli(?:@|(?=$|[\s;&|)])))",
        }
        self.assertIs(guard.matched_rule("npx -y @example/cli@latest --help", [rule]), rule)
        self.assertIsNone(guard.matched_rule("npx --help", [rule]))

    def test_nested_shell_c_commands_are_inspected(self):
        rule = guard.DEFAULT_RULES[0]
        for cmd in (
            "bash -lc 'cd repo && git push --force origin main'",
            'sh -c "cd repo && git push --force origin main"',
            "env FOO=1 bash -l -c -- 'git push --force origin main'",
            "bash \\\n  -lc 'git push --force origin main'",
        ):
            with self.subTest(cmd=cmd):
                self.assertIs(guard.matched_rule(cmd, [rule]), rule)
        for safe in (
            "bash -c 'echo \"git push --force origin main\"'",
            "echo 'bash -lc \"git push --force origin main\"'",
            "bash -lc 'git push --force origin main --help'",
        ):
            with self.subTest(safe=safe):
                self.assertIsNone(guard.matched_rule(safe, [rule]))


class DispatchTests(unittest.TestCase):
    def test_shell_mentions_do_not_count_as_dispatches(self):
        for cmd in (
            'rg "foo|dispatch.sh" hooks',
            "echo ok # ; dispatch.sh . brief.md 代码 label",
            "cat <<'EOF'\n| dispatch.sh . brief.md 代码 label\nEOF",
            "cat <<'EOF'\nwrapper run -- dispatch.sh\nEOF",
            "result='$(dispatch.sh . brief.md 结论 investigate)'",
            r'result="\$(dispatch.sh . brief.md 结论 investigate)"',
            'result="$(echo \'see | dispatch.sh\')"',
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(nudge.is_dispatch(cmd))

    def test_double_quoted_command_substitution_counts_as_dispatch(self):
        cmd = 'result="$(dispatch.sh . brief.md 结论 investigate)"'
        self.assertTrue(nudge.is_dispatch(cmd))
        self.assertEqual(nudge.kind("Bash", {"command": cmd}), "reset")
        [(kind, _, args)] = timing._dispatch_invocations(cmd)
        self.assertEqual((kind, args), ("结论", [".", "brief.md", "结论", "investigate"]))

    def test_native_and_shell_dispatches_clear_missed_heavy(self):
        import analytics

        dispatches = [
            (name, {}) for name in ("mcp_t3-code_delegate_task", "mcp__t3-code__delegate_task", "delegate_task")
        ] + [("Bash", {"command": "env STAGE=侦察 bash dispatch.sh dir brief 结论 label"})]
        for name, inp in dispatches:
            with self.subTest(name=name):
                self.assertEqual(nudge.kind(name, inp), "reset")
                # Cross the heavy-read limit, then dispatch within the follow window of a new streak.
                tools = ["Read"] * timing.HEAVY_READS + ["Edit"] + ["Read"] * 25
                ev = [(i, tool, {}, i, "model") for i, tool in enumerate(tools)]
                ev.append((len(ev), name, inp, len(ev), "model"))
                with (
                    patch.dict(os.environ, NUDGE_THRESHOLD="25"),
                    patch.object(analytics, "load_records", return_value=([], {})),
                    patch.object(analytics, "iter_main_sessions", return_value=[("src", "claude", "model", "", ev)]),
                ):
                    result = timing.analyze(0)
                self.assertEqual(result["dispatched_sessions"], 1)
                self.assertEqual(result["missed_heavy"], [])
                self.assertEqual(result["nudges"]["dispatch"], 1)

class NudgeTests(unittest.TestCase):
    def invoke(self, event):
        out = io.StringIO()
        with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), redirect_stdout(out):
            nudge.main(selftest=True)
        return json.loads(out.getvalue() or "{}")

    def claude_post(self, name):
        return self.invoke({"session_id": "claude", "tool_name": name})

    def agy_post(self, name):
        return self.invoke({"conversationId": "agy", "hookEventName": "PostToolUse", "toolCall": {"name": name}})

    def agy_pre(self):
        return self.invoke({"conversationId": "agy", "hookEventName": "PreInvocation"})

    def test_both_hosts_and_offline_simulation_nudge_once_per_streak(self):
        import analytics

        self.addCleanup(os.umask, os.umask(0o077))
        with tempfile.TemporaryDirectory() as state, patch.object(nudge, "STATE", state), \
                patch.dict(os.environ, {"RSTACK_DISPATCHED": "0"}), patch.object(nudge, "THRESHOLD", 25):
            events = []
            for reset, agy_reset in ((None, None), ("Edit", "edit_file"), ("delegate_task", "delegate_task")):
                if reset:
                    self.assertEqual(self.claude_post(reset), {})
                    self.assertEqual(self.agy_post(agy_reset), {})
                    self.assertEqual(self.agy_pre(), {})
                    self.assertEqual((Path(state) / "claude").read_text(), "0,0")
                    self.assertEqual((Path(state) / "agy-agy").read_text(), "0,0")
                    events.append(reset)
                for n in range(1, 76 if reset is None else 26):
                    events.append("Read")
                    with self.subTest(reset=reset, n=n):
                        claude = self.claude_post("Read")
                        self.assertEqual(self.agy_post("view_file"), {})
                        agy = self.agy_pre()
                        if n == 25:
                            expected = nudge.MSG.format(n=n)
                            self.assertEqual(claude, {"hookSpecificOutput": {
                                "hookEventName": "PostToolUse", "additionalContext": expected,
                            }})
                            self.assertEqual(agy, {"injectSteps": [{"systemMessage": {"systemMessage": expected}}]})
                            self.assertEqual(self.agy_pre(), {})
                        else:
                            self.assertEqual(claude, {})
                            self.assertEqual(agy, {})
            ev = [(i, name, {}, i, "model") for i, name in enumerate(events)]
            with patch.dict(os.environ, NUDGE_THRESHOLD="25"), \
                    patch.object(analytics, "load_records", return_value=([], {})), \
                    patch.object(analytics, "iter_main_sessions", return_value=[("src", "claude", "model", "", ev)]):
                self.assertEqual(timing.analyze(0)["nudges"]["total"], 3)

    def test_legacy_state_does_not_repeat_a_nudge(self):
        self.addCleanup(os.umask, os.umask(0o077))
        with tempfile.TemporaryDirectory() as state, patch.object(nudge, "STATE", state), \
                patch.dict(os.environ, {"RSTACK_DISPATCHED": "0"}), patch.object(nudge, "THRESHOLD", 25):
            claude, agy = Path(state) / "claude", Path(state) / "agy-agy"
            for raw, count in (("26", 26), ("26,1", 26), ("50,2", 50)):
                with self.subTest(raw=raw):
                    claude.write_text(raw)
                    agy.write_text(raw)
                    self.assertEqual(nudge._read_state(claude), (count, 1))
                    self.assertEqual(self.agy_pre(), {})
                    self.assertEqual(self.claude_post("Read"), {})
                    self.assertEqual(self.agy_post("view_file"), {})
                    self.assertEqual(self.agy_pre(), {})
                    self.assertEqual(claude.read_text(), f"{count + 1},1")
                    self.assertEqual(agy.read_text(), f"{count + 1},1")

    def test_claude_keeps_nudged_state_when_threshold_increases(self):
        self.addCleanup(os.umask, os.umask(0o077))
        with tempfile.TemporaryDirectory() as state, patch.object(nudge, "STATE", state), \
                patch.dict(os.environ, {"RSTACK_DISPATCHED": "0"}), patch.object(nudge, "THRESHOLD", 25):
            path = Path(state) / "claude"
            path.write_text("24,0")
            self.assertEqual(self.claude_post("Read")["hookSpecificOutput"]["additionalContext"],
                             nudge.MSG.format(n=25))
            self.assertEqual(self.claude_post("Read"), {})
            self.assertEqual(path.read_text(), "26,1")

            with patch.object(nudge, "THRESHOLD", 50):
                for count in range(27, 51):
                    with self.subTest(count=count):
                        self.assertEqual(self.claude_post("Read"), {})
                        self.assertEqual(path.read_text(), f"{count},1")
                self.assertEqual(self.claude_post("Edit"), {})
                self.assertEqual(path.read_text(), "0,0")
                for _ in range(49):
                    self.assertEqual(self.claude_post("Read"), {})
                self.assertEqual(self.claude_post("Read")["hookSpecificOutput"]["additionalContext"],
                                 nudge.MSG.format(n=50))

    def test_dispatched_sessions_skip_counting_and_injection_in_both_hosts(self):
        with tempfile.TemporaryDirectory() as state, patch.object(nudge, "STATE", state), \
                patch.dict(os.environ, {"RSTACK_DISPATCHED": "1"}), patch.object(nudge, "THRESHOLD", 25), \
                patch.object(nudge, "_log_hit") as log_hit:
            claude, agy = Path(state) / "claude", Path(state) / "agy-agy"
            claude.write_text("24,0")
            agy.write_text("25,0")
            for event, expected in (
                ({"session_id": "claude", "tool_name": "Read"}, ""),
                ({"conversationId": "agy", "hookEventName": "PreInvocation"}, "{}\n"),
                ({"conversationId": "agy", "hookEventName": "PostToolUse", "toolCall": {"name": "view_file"}}, "{}\n"),
            ):
                with self.subTest(event=event):
                    out = io.StringIO()
                    with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), redirect_stdout(out):
                        nudge.main()
                    self.assertEqual(out.getvalue(), expected)
            self.assertEqual((claude.read_text(), agy.read_text()), ("24,0", "25,0"))
            log_hit.assert_not_called()



class InstallHooksTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="rstack-hooks-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_install_codex_skips_when_hooks_json_absent(self):
        codex_home = self.root / "codex-empty"
        codex_home.mkdir()
        buf = io.StringIO()
        with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}, clear=False), redirect_stdout(buf):
            install_hooks.install_codex(HOOKS_DIR)
        self.assertFalse((codex_home / "hooks.json").exists())
        self.assertIn("跳过 Codex Hook", buf.getvalue())

    def test_install_codex_merges_idempotently_and_preserves_symlink(self):
        codex_home = self.root / "codex"
        codex_home.mkdir()
        real_hooks = self.root / "real_hooks.json"
        real_hooks.write_text(json.dumps({
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo keep"}]}]}
        }), encoding="utf-8")
        link = codex_home / "hooks.json"
        link.symlink_to(real_hooks)

        with patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}, clear=False), redirect_stdout(io.StringIO()):
            install_hooks.install_codex(HOOKS_DIR)
            first = json.loads(real_hooks.read_text(encoding="utf-8"))
            install_hooks.install_codex(HOOKS_DIR)
            second = json.loads(real_hooks.read_text(encoding="utf-8"))

        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), real_hooks.resolve())
        self.assertEqual(first, second)
        cmds = [h["command"] for g in first["hooks"]["PreToolUse"] for h in g.get("hooks", [])]
        self.assertIn("echo keep", cmds)
        self.assertTrue(any("pretool_guard.py" in c for c in cmds))

    def test_agy_hook_targets_scans_both_default_and_gemini_home(self):
        fake_home = self.root / "home"
        default_cfg = fake_home / ".gemini" / "config"
        custom_cfg = self.root / "custom-gemini" / "config"
        t3_cfg = fake_home / ".t3" / "userdata" / "providers" / "antigravity" / "inst1" / "config"
        for d in (default_cfg, custom_cfg, t3_cfg):
            d.mkdir(parents=True)

        env = {"HOME": str(fake_home), "GEMINI_HOME": str(custom_cfg.parent)}
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("AGY_CONFIG_DIRS", None)
            targets = [p.resolve() for p in install_hooks.agy_hook_targets()]

        self.assertEqual(
            targets,
            [
                (default_cfg / "hooks.json").resolve(),
                (custom_cfg / "hooks.json").resolve(),
                (t3_cfg / "hooks.json").resolve(),
            ],
        )


if __name__ == "__main__":
    unittest.main()
