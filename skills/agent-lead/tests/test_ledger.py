"""agent-lead 台账与派发的回归测试：python3 -I -m unittest discover -s skills/agent-lead/tests"""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
# ledger 在导入时就算好台账路径：先把 RSTACK_HOME 指到临时目录，任何漏掉的 patch 都写不到真实台账。
_SANDBOX = tempfile.TemporaryDirectory(prefix="agent-lead-test-")
os.environ["RSTACK_HOME"] = _SANDBOX.name

import ledger  # noqa: E402

assert ledger.LEDGER.startswith(_SANDBOX.name), ledger.LEDGER

ZERO_EVENTS = {"cmds": 0, "fail": 0, "env": 0, "env_samples": []}


class Home(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.state = self.home / "state" / "delegate"
        self.runs = self.state / "runs"
        self.runs.mkdir(parents=True)
        for k, v in {"STATE": str(self.state), "LEDGER": str(self.state / "records.jsonl"),
                     "RUNS": str(self.runs)}.items():
            p = patch.object(ledger, k, v)
            p.start()
            self.addCleanup(p.stop)

    def run_dir(self, name, **meta):
        d = self.runs / name
        d.mkdir()
        meta.setdefault("workdir", str(self.home))
        (d / "meta").write_text("".join(f"{k}={v}\n" for k, v in meta.items()))
        return d


def note_args(run, verdict="pass", cause=None, gap=None):
    return SimpleNamespace(run=str(run), verdict=verdict, cause=cause, gap=gap, level="中", hand_fixed=False,
                           comment="c", task="t", accepted=None, rejected=None, missed=None, gap_detail="")


class LedgerWrites(Home):
    def test_runtime_cli_works_with_only_ledger_file(self):
        standalone = self.home / "ledger.py"
        shutil.copyfile(SCRIPTS / "ledger.py", standalone)
        run = self.run_dir("20261201-100000-codex-build", task="build", stage="施工")
        args_by_command = [
            ["auto", str(run)],
            ["note", str(run), "--verdict", "pass", "--level", "中", "--task", "build", "--comment", "ok"],
            ["scored", str(run), "--strict"],
            ["note-cmd", str(run)],
            ["list", "--last", "1"],
        ]
        for args in args_by_command:
            with self.subTest(command=args[0]):
                result = subprocess.run(
                    [sys.executable, "-IB", str(standalone), *args],
                    env=dict(os.environ, RSTACK_HOME=str(self.home)), capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["verdict"], "pass")

    def test_auto_during_note_is_not_lost(self):
        a = self.run_dir("20261201-100000-a", task="20261201-a", stage="侦察")
        b = self.run_dir("20261201-110000-b", task="20261201-b", stage="侦察")
        ledger.cmd_auto(SimpleNamespace(run=str(a)))

        loaded = threading.Event()
        real_load = ledger.load

        def slow_load():
            rows = real_load()
            loaded.set()
            time.sleep(1.0)  # note 读完、写回之前，另一个派发结束并追加
            return rows

        with patch.object(ledger, "load", slow_load):
            t = threading.Thread(target=ledger.cmd_note, args=(note_args(a),))
            t.start()
            self.addCleanup(t.join, 10)  # 断言失败时也先等线程写完，再撤 patch
            self.assertTrue(loaded.wait(5))
            env = dict(os.environ, RSTACK_HOME=str(self.home))
            p = subprocess.Popen([sys.executable, "-I", str(SCRIPTS / "ledger.py"), "auto", str(b)], env=env)
            time.sleep(0.3)
            self.assertIsNone(p.poll(), "auto 应等 note 释放锁")
            t.join(10)
            self.assertEqual(p.wait(10), 0)

        rows = {r["run"]: r for r in ledger.load()}
        self.assertEqual(set(rows), {a.name, b.name})
        self.assertEqual(rows[a.name]["verdict"], "pass")

    def test_save_replaces_atomically_and_keeps_private_mode(self):
        a = self.run_dir("20261201-100000-a", task="20261201-a", stage="侦察")
        ledger.cmd_auto(SimpleNamespace(run=str(a)))
        ledger.cmd_note(note_args(a))
        self.assertEqual([p.name for p in self.state.iterdir() if p.name.endswith(".tmp")], [])
        self.assertEqual(os.stat(ledger.LEDGER).st_mode & 0o777, 0o600)


def rec(run, task, verdict="pass", stage="施工", **kw):
    return dict(run=run, task_id=task, stage=stage, verdict=verdict, **kw)


class RetroWindow(unittest.TestCase):
    W1 = ("2026-12-01", "2026-12-08")
    W2 = ("2026-12-08", "2026-12-15")

    def report(self, rows, window):
        since, until = (ledger.parse_since_ts(x) for x in window)
        with patch.object(ledger, "load", return_value=rows), \
                patch.object(ledger, "run_events", return_value=ZERO_EVENTS):
            return ledger.retro_report(since, until)

    def test_later_rework_does_not_rewrite_past_window(self):
        first = [rec("20261202-100000-a", "t-a")]
        later = first + [rec("20261209-100000-a2", "t-a", "fail", cause="brief", gap="scope"),
                         rec("20261209-120000-rv", "t-a", stage="审查", accepted=1, rejected=0)]
        before, after = self.report(first, self.W1), self.report(later, self.W1)
        for k in ("tasks_total", "one_pass", "final_pass", "rounds", "causes", "gaps", "by_stage"):
            self.assertEqual(before[k], after[k], k)
        self.assertEqual(after["one_pass"], 1)
        self.assertEqual(after["efficiency"]["runs"], before["efficiency"]["runs"])

    def test_window_without_scored_tasks_does_not_crash(self):
        r = self.report([rec("20261202-100000-a", "t-a", verdict=None)], self.W1)
        self.assertEqual((r["scored_tasks"], r["one_pass"], r["unscored"]), (0, 0, ["t-a"]))

    def test_eval_rounds_are_scored_separately_from_shared_tasks(self):
        rows = [rec("20261202-100000-build", "build", origin="me"),
                rec("20261202-110000-recon", "recon", stage="侦察", origin="me"),
                rec("20261202-120000-build-eval", "build", "partial", stage="评估", origin="me"),
                rec("20261209-120000-recon-eval", "recon", stage="评估", origin="me"),
                rec("20261202-130000-build-review", "build", stage="审查")]
        report = self.report(rows, self.W1)
        for stage in ("施工·审查过", "侦察", "评估"):
            stats = report["by_stage"][stage]
            self.assertEqual((stats["tasks"], stats["rounds"], stats["mean_rounds"]), (1, 1, 1.0))
            self.assertEqual(stats["one_pass"], int(stage != "评估"))
        self.assertEqual(report["tasks_total"], 3)
        later = self.report(rows, self.W2)
        self.assertEqual(later["reopened"]["tasks"], 0)
        self.assertEqual(later["by_stage"]["评估"]["one_pass"], 1)

        out = io.StringIO()
        with patch.object(ledger, "load", return_value=rows), redirect_stdout(out):
            ledger.cmd_stats(SimpleNamespace(since=self.W1[0], by_model=False))
        for stage in ("施工 · 审查过", "侦察"):
            self.assertIn(f"me · {stage}：任务 1，一次通过 1/1，最终通过 1/1，平均轮次 1.0", out.getvalue())
        self.assertIn("me · 评估：任务 2，一次通过 1/2，最终通过 1/2，平均轮次 1.0", out.getvalue())

    def test_cross_window_rework_is_reported_as_reopened(self):
        rows = [rec("20261202-100000-a", "t-a"),
                rec("20261209-100000-a2", "t-a", "fail", cause="brief", gap="scope"),
                rec("20261203-100000-b", "t-b"),
                rec("20261210-100000-c", "t-c")]
        r = self.report(rows, self.W2)
        self.assertEqual(r["tasks_total"], 1)  # 只有 t-c 首派在本期
        ro = r["reopened"]
        self.assertEqual((ro["tasks"], ro["rounds"]), (1, 1))
        self.assertEqual(ro["causes"], {"brief": 1})
        self.assertEqual(ro["gaps"], {"scope": 1})
        self.assertEqual(ro["items"][0]["task"], "t-a")
        self.assertEqual((ro["items"][0]["rounds_before"], ro["items"][0]["verdict"]), (1, "fail"))

    def test_reopened_round_without_note_is_unscored(self):
        rows = [rec("20261202-100000-a", "t-a"), rec("20261209-100000-a2", "t-a", verdict=None)]
        self.assertIn("t-a", self.report(rows, self.W2)["unscored"])

    def test_rounds_ordered_by_start_not_append_order(self):
        # 长任务首轮先开始、后结束，台账里排在第二轮之后
        rows = [rec("20261209-100000-a2", "t-a", "fail", cause="env"), rec("20261207-100000-a", "t-a")]
        self.assertEqual(self.report(rows, self.W1)["tasks_total"], 1)
        self.assertEqual(self.report(rows, self.W2)["reopened"]["tasks"], 1)

class LedgerFailureAccounting(Home):
    def test_startup_failure_does_not_mark_a_build_as_reviewed(self):
        rows = [rec("20261202-100000-build", "build", origin="me"),
                rec("20261202-110000-review", "build", stage="审查", verdict=None,
                    exit=127, exit_type="startup_failure")]
        window = RetroWindow.W1
        for has_artifact in (False, True):
            if has_artifact:
                run = self.run_dir(rows[1]["run"])
                (run / "final.md").write_text("Review findings")
            report = RetroWindow().report(rows, window)
            self.assertIn("施工·审查过" if has_artifact else "施工", report["by_stage"])
            self.assertIn(rows[1]["run"], report["unscored"])
            out = io.StringIO()
            with patch.object(ledger, "load", return_value=rows), redirect_stdout(out):
                ledger.cmd_stats(SimpleNamespace(since=window[0], by_model=False))
            self.assertEqual("审查过" in out.getvalue(), has_artifact)

    def test_retro_includes_dispatch_timeouts_without_run_artifacts(self):
        rows = [rec("20261202-100000-legacy", "legacy", exit=124),
                rec("20261202-110000-typed", "typed", exit_type="timeout")]
        since, until = map(ledger.parse_since_ts, RetroWindow.W1)
        with patch.object(ledger, "load", return_value=rows):
            efficiency = ledger.retro_report(since, until)["efficiency"]
        self.assertEqual(efficiency["env_failures"], 2)
        self.assertEqual(list(self.runs.iterdir()), [])

    def test_retro_and_efficiency_use_core_fields_and_slowest_five(self):
        rows = [rec(f"20261202-10000{i}-build", f"build-{i}", secs=i) for i in range(1, 7)]
        for row in rows:
            run = self.run_dir(row["run"])
            (run / "events.jsonl").write_text(json.dumps({
                "type": "item.completed",
                "item": {"type": "command_execution", "exit_code": 2, "aggregated_output": "error: Permission denied"},
            }))
        rows.append(rec("20261202-110000-design", "design", stage="评审", cli="agy", secs=30))
        legacy = self.run_dir(rows[-1]["run"], backend="agy")
        (legacy / "events.jsonl").write_text('{"conversation_id":"legacy","usage":{"input_tokens":1}}')
        since, until = map(ledger.parse_since_ts, RetroWindow.W1)
        out = io.StringIO()
        with patch.object(ledger, "load", return_value=rows), redirect_stdout(out):
            report = ledger.retro_report(since, until)
            ledger.cmd_efficiency(SimpleNamespace(since=RetroWindow.W1[0]))
        self.assertEqual(set(report), {
            "tasks_total", "scored_tasks", "unscored", "tasks", "rounds", "mean_rounds",
            "one_pass", "final_pass", "hand_fixed", "mean_secs", "causes", "gaps", "gap_details",
            "by_stage", "by_lead", "reopened", "reviews", "efficiency",
        })
        efficiency = report["efficiency"]
        self.assertEqual(set(efficiency), {"runs", "cmds", "failed_cmds", "env_failures", "by_stage", "slowest"})
        self.assertEqual(tuple(efficiency[k] for k in ("runs", "cmds", "failed_cmds", "env_failures")), (7, 6, 6, 6))
        self.assertEqual(efficiency["by_stage"]["施工"], {
            "runs": 6, "mean_secs": 4, "mean_cmds": 1.0, "failed_cmds": 6, "env_failures": 6,
        })
        self.assertEqual(efficiency["by_stage"]["评审"]["mean_cmds"], 0)
        self.assertEqual([r["secs"] for r in efficiency["slowest"]], [30, 6, 5, 4, 3])
        self.assertIn("施工：6 轮，平均 4s，平均命令 1，失败命令 6，环境/超时 6", out.getvalue())
        self.assertIn("最慢 5 轮", out.getvalue())
        self.assertNotIn(rows[0]["run"], out.getvalue())

    def test_command_failures_require_diagnostics_and_include_dispatch_timeout(self):
        run = self.run_dir("20261202-100000-timeout", exit=124)
        samples = [
            (1, '  287\tcode: "AUTH_REQUIRED",'),
            (1, "  452\tnoSpaceAccess={noSpaceAccess}"),
            (2, "历史说明：完整构建遇到 EACCES；最终像素截图尚未核验。"),
            (1, '\treturn nil, errors.New("test JWKS fetch timed out")'),
            (128, "  ok: cli_missing_json (wait timed out) -> null\nfatal: bad revision"),
            (0, "curl: (28) Connection timed out after 7001 milliseconds"),
            (28, "curl: (28) Connection timed out after 7001 milliseconds"),
            (2, "error: cannot lock ref: Read-only file system"),
            (4, '{\n  "status": "error",\n  "error": {"message": "Request timed out"}\n}'),
            (124, ""),
        ]
        (run / "events.jsonl").write_text("".join(json.dumps({
            "type": "item.completed", "item": {"type": "command_execution", "exit_code": rc,
                                               "aggregated_output": output},
        }) + "\n" for rc, output in samples))
        self.assertEqual([bool(ledger.command_env_error({"exit_code": rc, "aggregated_output": output}))
                          for rc, output in samples[:5]], [False] * 5)
        events = ledger.run_events(run.name)
        self.assertEqual((events["cmds"], events["fail"], events["env"]), (10, 9, 5))
        (run / "events.jsonl").unlink()
        self.assertEqual(ledger.run_events(run.name)["env"], 1)
        (run / "meta").unlink()
        for record in ({"exit": 124}, {"exit_type": "timeout"}):
            self.assertEqual(ledger.run_events(run.name, record=record)["env"], 1)

    def test_later_success_covers_startup_with_no_artifact(self):
        good = rec("20261202-110000-good", "rerun", exit=0, secs=617)
        failed = rec("20261202-110009-failed", "rerun", verdict=None, exit=1, secs=1)
        failed_dir = self.run_dir(failed["run"])
        (failed_dir / "stderr.log").write_text("Error: thread already has an active writer")
        lone = rec("20261202-120000-lone", "lone", verdict=None, exit=127, exit_type="startup_failure")
        rows = [failed, good, lone]
        window = RetroWindow.W1
        self.assertEqual(RetroWindow().report(rows, window)["unscored"], ["lone"])
        out = io.StringIO()
        with patch.object(ledger, "load", return_value=rows), redirect_stdout(out):
            ledger.cmd_stats(SimpleNamespace(since=window[0], by_model=False))
        self.assertIn("未复核记账：lone", out.getvalue())
        (failed_dir / "final.md").write_text("有实际产物")
        self.assertEqual(RetroWindow().report(rows, window)["unscored"], ["rerun", "lone"])

    def test_scored_checks_startup_coverage_without_weakening_strict_mode(self):
        good = rec("20261202-110000-good", "retry", exit=0, secs=60)
        startup = rec("20261202-110010-startup", "retry", verdict=None, exit=127,
                      exit_type="startup_failure")
        with patch.object(ledger, "load", return_value=[good, startup]):
            ledger.cmd_scored(SimpleNamespace(run=startup["run"]))
            with self.assertRaisesRegex(SystemExit, "^3$"), patch.object(sys, "stderr", io.StringIO()):
                ledger.cmd_scored(SimpleNamespace(run=startup["run"], strict=True))


class DispatchTaskId(Home):
    def dispatch(self, label, task=None):
        env = {k: v for k, v in os.environ.items() if k not in ("RSTACK_DISPATCHED", "TASK", "RESUME", "REVIEW", "REVIEW_BASE", "STAGE")}
        env["RSTACK_HOME"] = str(self.home)
        if task:
            env["TASK"] = task
        missing = self.home / "no-such-brief.md"  # 过了 task_id 检查后会停在「brief 不存在」，不会真的派发
        return subprocess.run(["bash", str(SCRIPTS / "dispatch.sh"), str(self.home), str(missing), "结论", label],
                              env=env, capture_output=True, text=True, timeout=30)

    def setUp(self):
        super().setUp()
        self.today = time.strftime("%Y%m%d")
        self.run_dir(f"{self.today}-100000-codex-x", task=f"{self.today}-fix-login", stage="侦察")

    def test_new_dispatch_with_existing_task_id_is_rejected(self):
        p = self.dispatch("fix-login")
        self.assertEqual(p.returncode, 2)
        self.assertIn("已存在", p.stderr)
        self.assertIn(f"TASK={self.today}-fix-login", p.stderr)

    def test_other_label_and_explicit_task_pass_the_check(self):
        for p in (self.dispatch("fix-logout"), self.dispatch("fix-login", task=f"{self.today}-fix-login")):
            self.assertNotIn("已存在", p.stderr)
            self.assertIn("brief 不存在", p.stderr)


THREAD = "01234567-89ab-cdef-0123-456789abcdef"  # check-public:ignore 合成会话 id


class NoteScoring(Home):
    def cli(self, *args):
        env = dict(os.environ, RSTACK_HOME=str(self.home))
        return subprocess.run([sys.executable, "-I", str(SCRIPTS / "ledger.py"), *args], env=env,
                              capture_output=True, text=True, timeout=30)

    def dispatch(self, **extra):
        env = {k: v for k, v in os.environ.items() if k not in ("RSTACK_DISPATCHED", "TASK", "RESUME", "REVIEW", "REVIEW_BASE", "STAGE")}
        env.update(RSTACK_HOME=str(self.home), **extra)
        missing = str(self.home / "no-such-brief.md")
        args = ["-", missing] if "RESUME" in extra else [str(self.home), missing, "代码", "login"]
        return subprocess.run(["bash", str(SCRIPTS / "dispatch.sh"), *args], env=env,
                              capture_output=True, text=True, timeout=30)

    def setUp(self):
        super().setUp()
        self.run = self.run_dir("20261201-100000-codex-login", task="20261201-login", stage="施工", deliver="代码",
                                backend="codex", thread=THREAD, label="login")
        ledger.cmd_auto(SimpleNamespace(run=str(self.run)))

    def test_gap_detail_is_stored_and_cleared_on_renote(self):
        p = self.cli("note", str(self.run), "--verdict", "stop", "--cause", "brief", "--gap", "fact",
                     "--gap-detail", "接口前缀写成 /v1", "--level", "中", "--task", "t", "--comment", "c")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(ledger.find(str(self.run))["gap_detail"], "接口前缀写成 /v1")
        ledger.cmd_note(note_args(self.run))
        self.assertIsNone(ledger.find(str(self.run))["gap_detail"])

    def test_free_text_cause_points_to_gap_detail(self):
        p = self.cli("note", str(self.run), "--verdict", "stop", "--cause", "用户中途改规则",
                     "--level", "中", "--task", "t", "--comment", "c")
        self.assertEqual(p.returncode, 2)
        self.assertIn("--gap-detail", p.stderr)
        p = self.cli("note", str(self.run), "--verdict", "partial", "--level", "中", "--task", "t", "--comment", "c")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("right_stop", p.stderr)

    def test_scored_and_note_cmd(self):
        p = self.cli("scored", str(self.run))
        self.assertEqual(p.returncode, 3)
        self.assertIn(str(self.run), p.stderr)
        self.assertIn("--gap-detail", p.stderr)
        self.assertEqual(shlex.split(self.cli("note-cmd", str(self.run)).stdout)[-2:], ["--verdict", "pass"])
        self.assertEqual(self.cli("scored", str(self.runs / "no-such-run")).returncode, 0)
        ledger.cmd_note(note_args(self.run))
        self.assertEqual(self.cli("scored", str(self.run)).returncode, 0)
        self.assertIn("--gap-detail", self.cli("note-cmd", str(self.run)).stdout)

    def test_resume_and_task_refuse_unscored_previous_round(self):
        for extra in ({"RESUME": "20261201-login"}, {"TASK": "20261201-login"}):
            for flag in ("", "0", "true"):
                with self.subTest(flag=flag, **extra):
                    p = self.dispatch(**extra, ALLOW_UNSCORED=flag)
                    self.assertEqual(p.returncode, 2, extra)
                    self.assertIn("还没记评定", p.stderr)
            p = self.dispatch(**extra, ALLOW_UNSCORED="1")
            self.assertIn("brief 不存在", p.stderr, extra)
        ledger.cmd_note(note_args(self.run, "stop", cause="env"))
        for extra in ({"RESUME": "20261201-login"}, {"TASK": "20261201-login"}):
            self.assertIn("brief 不存在", self.dispatch(**extra).stderr, extra)

    def score_run(self, name, stage="施工", task=None, **meta):
        run = self.run_dir(name, task=task or name, stage=stage, label="run label", **meta)
        ledger.cmd_auto(SimpleNamespace(run=str(run)))
        return run

    def test_concise_first_pass_uses_label_and_ignores_only_startup_rounds_in_bucket(self):
        for stage in ("侦察", "施工"):
            self.score_run(f"20261202-090000-{stage}-startup", stage, stage, exit=127,
                           exit_type="startup_failure")
            self.score_run(f"20261202-091000-{stage}-eval", "评估", stage)
            run = self.score_run(f"20261202-092000-{stage}-pass", stage, stage, exit=0)
            hint = self.cli("note-cmd", str(run))
            self.assertEqual(shlex.split(hint.stdout)[1:], ["note", str(run), "--verdict", "pass"])
            result = self.cli("note", str(run), "--verdict", "pass")
            self.assertEqual(result.returncode, 0, result.stderr)
            row = ledger.find(str(run))
            self.assertEqual(row["task"], "run label")
            self.assertIsNone(row["comment"])
            self.assertIsNone(row["level"])

    def test_concise_requires_full_fields_for_abnormal_or_review_rounds(self):
        for stage, meta in (
            ("评估", {}), ("审查", {}), ("评审", {}),
            ("施工", {"exit": 1}), ("施工", {"warn": "changed"}),
            ("施工", {"resume_of": "past-run"}),
        ):
            with self.subTest(stage=stage, meta=meta):
                run = self.score_run(f"20261202-100000-{len(ledger.load())}", stage, **meta)
                result = self.cli("note", str(run), "--verdict", "pass")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("--task, --comment", result.stderr)
                self.assertIn("--comment", self.cli("note-cmd", str(run)).stdout)
                result = self.cli("note", str(run), "--verdict", "pass", "--task", "t", "--comment", "c")
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_concise_rejects_nonpass_and_annotated_scores(self):
        run = self.score_run("20261202-100000-unscored")
        before = ledger.find(str(run))
        for verdict, options in [
            ("pass", ("--hand-fixed",)), ("pass", ("--cause", "env")),
            ("pass", ("--gap", "scope")), ("pass", ("--gap-detail", "")),
            ("partial", ()), ("fail", ()), ("stop", ()),
        ]:
            with self.subTest(verdict=verdict, options=options):
                result = self.cli("note", str(run), "--verdict", verdict, *options)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("--task, --comment", result.stderr)
                self.assertEqual(ledger.find(str(run)), before)

    def test_earlier_recon_blocks_concise_build_and_rescore_preserves_prior_score(self):
        build = self.score_run("20261202-110000-build", task="shared")
        recon = self.score_run("20261202-100000-recon", "侦察", "shared")
        result = self.cli("note", str(build), "--verdict", "pass")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("--comment", self.cli("note-cmd", str(build)).stdout)
        ledger.cmd_note(note_args(recon, "stop", cause="brief", gap="fact"))
        before = ledger.find(str(recon))
        result = self.cli("note", str(recon), "--verdict", "pass")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(ledger.find(str(recon)), before)
        self.assertIn("--comment", self.cli("note-cmd", str(recon)).stdout)


    def test_review_missed_only_backfill_and_stats_for_both_review_types(self):
        legacy = self.run_dir("20261201-110000-codex-legacy-review", task="20261201-login", stage="审查")
        review = self.run_dir("20261201-120000-codex-blind-review", task="20261201-blind", stage="审查",
                              review_base_ref="HEAD", review_base_sha="a" * 40)
        for run in (legacy, review):
            ledger.cmd_auto(SimpleNamespace(run=str(run)))
            before = ledger.find(str(run))
            result = self.cli("note", str(run), "--missed", "3")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("--verdict", result.stderr)
            self.assertEqual(ledger.find(str(run)), before)
            result = self.cli("note", str(run), "--verdict", "partial", "--level", "高", "--task", "审查说明",
                              "--comment", "原评定", "--accepted", "2", "--rejected", "1")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("[--missed <N>]", self.cli("note-cmd", str(run)).stdout)

        before = ledger.find(str(review))
        backfill = self.cli("note", str(review), "--missed", "3")
        self.assertEqual(backfill.returncode, 0, backfill.stderr)
        self.assertEqual(ledger.find(str(review)), dict(before, missed=3))
        backfill = self.cli("note", str(review), "--missed", "4", "--comment", "终审发现")
        self.assertEqual(backfill.returncode, 0, backfill.stderr)
        self.assertEqual(ledger.find(str(review)), dict(before, missed=4, comment="原评定；终审发现"))

        ledger.cmd_note(note_args(self.run))
        stats = self.cli("stats", "--since", "2026-12-01")
        self.assertEqual(stats.returncode, 0, stats.stderr)
        self.assertIn("施工 · 审查过：任务 1", stats.stdout)
        self.assertIn("2 轮，有采纳的 2 轮", stats.stdout)
        self.assertIn("漏报 4", stats.stdout)

        design = self.run_dir("20261201-130000-codex-design", task="design", stage="评审")
        ledger.cmd_auto(SimpleNamespace(run=str(design)))
        ledger.cmd_note(note_args(design))
        result = self.cli("note", str(design), "--missed", "0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(ledger.find(str(design))["missed"], 0)

    def test_note_rejects_wrong_stage_and_negative_review_counts_without_writing(self):
        ledger.cmd_note(note_args(self.run))
        review = self.run_dir("20261201-110000-codex-check-review", task="check", stage="审查")
        ledger.cmd_auto(SimpleNamespace(run=str(review)))
        ledger.cmd_note(note_args(review))
        before = Path(ledger.LEDGER).read_bytes()
        invalid = self.cli("note", str(self.run), "--missed", "1", "--comment", "保留原评定")
        self.assertEqual(invalid.returncode, 2, invalid.stderr)
        self.assertIn("仅审查或评审轮", invalid.stderr)
        for key in ("accepted", "rejected", "missed"):
            invalid = self.cli("note", str(review), "--verdict", "pass", "--level", "高",
                               "--task", "t", "--comment", "c", f"--{key}", "-1")
            self.assertEqual(invalid.returncode, 2, invalid.stderr)
            self.assertIn("必须为非负整数", invalid.stderr)
        invalid = self.cli("note", str(review), "--missed", "-1")
        self.assertEqual(invalid.returncode, 2, invalid.stderr)
        for other in (("--accepted", "0"), ("--gap-detail", ""), ("--hand-fixed",), ("--level", "低")):
            invalid = self.cli("note", str(review), "--missed", "1", *other)
            self.assertEqual(invalid.returncode, 2, invalid.stderr)
        self.assertEqual(Path(ledger.LEDGER).read_bytes(), before)



class LedgerCommands(Home):
    def test_eval_note_template_quotes_run_path(self):
        run = str(self.runs / "someone's eval")
        args = shlex.split(ledger.note_template(run, "评估"))
        self.assertEqual(args[1:5], ["note", run, "--verdict", "<pass|partial|fail|stop>"])
        self.assertNotIn("--accepted", args)
        self.assertNotIn("--rejected", args)

    def test_list_nonpositive_limit_prints_nothing(self):
        row = rec("build", "task")
        ledger.save([row])
        for limit in (0, -1, 1):
            with self.subTest(limit=limit):
                out = io.StringIO()
                with patch.object(sys, "argv", ["ledger.py", "list", "--last", str(limit)]), redirect_stdout(out):
                    ledger.main()
                expected = [row] if limit == 1 else []
                self.assertEqual([json.loads(line) for line in out.getvalue().splitlines()], expected)

    def test_historical_defaults(self):
        run = self.run_dir("old-codex", task="old", stage="施工", thread=THREAD)
        ledger.cmd_auto(SimpleNamespace(run=str(run)))
        row = ledger.find(str(run))
        self.assertEqual((row["cli"], row["model_src"], ledger.lead_of([row])),
                         ("codex", "default", "claude（旧）"))


class DispatchHelper(Home):
    def cli(self, *args, **extra):
        names = ("CLI", "MODEL", "EFFORT", "TIMEOUT", "LEAD_CLI", "LEAD_MODEL", "AGENT_LEAD_CONFIG",
                 "ANTIGRAVITY_CONVERSATION_ID", "CODEX_THREAD_ID", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")
        env = {k: v for k, v in os.environ.items() if k not in names}
        env.update(RSTACK_HOME=str(self.home), CODEX_HOME=str(self.home), **extra)
        return subprocess.run([sys.executable, "-I", str(SCRIPTS / "dispatch_helper.py"), *map(str, args)],
                              env=env, capture_output=True, text=True, timeout=30)

    def test_git_write_conflicts_prints_only_unauthorized_lines_in_order(self):
        brief = self.home / "brief.md"
        brief.write_text("Run git commit.\nRun git push origin topic.\nRun git push again.\n"
                         "## Business Risk\n- Authorized writes: git commit.\n")
        result = self.cli("git-write-conflicts", brief)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "2:Run git push origin topic.\n3:Run git push again.\n")

    def test_resolve_config_uses_shared_model_cache_and_keeps_resume_route(self):
        config = self.home / "route.json"
        config.write_text(json.dumps({
            "lead": {"cli": "agy", "model": "gemini-lead"},
            "writable_dirs": ["~/with spaces"],
        }))
        (self.home / "models_cache.json").write_text(json.dumps({"models": [
            {"slug": "gpt-6.9-astra"}, {"slug": "gpt-6.10-astra"},
            {"slug": "gpt-9-astra", "visibility": "hide"},
        ]}))
        env = {"AGENT_LEAD_CONFIG": str(config), "HOME": str(self.home)}
        result = self.cli("resolve-config", "评审", **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        route, writable = result.stdout.splitlines()
        self.assertEqual(route.split("\x1f"),
                         ["codex", "gpt-6.10-astra", "default", "high", "1800", "agy", "gemini-lead"])
        self.assertEqual(writable, str(self.home / "with spaces"))
        result = self.cli("resolve-config", "施工", "codex", "original-model", "override", CLI="codex", **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split("\x1f")[:4], ["codex", "original-model", "override", "medium"])
        (self.home / "models_cache.json").unlink()
        result = self.cli("resolve-config", "评审", **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split("\x1f")[1], "astra")

    def test_legacy_routes_work_with_all_three_live_leads(self):
        cfg = self.home / "route.json"
        cfg.write_text(json.dumps({
            "lead": {"cli": "claude", "model": "claude-fixture"},
            "stages": {
                "design": {"cli": "agy", "model": "gemini-fixture", "effort": "model",
                           "alt_when_same_cli_as_lead": {"cli": "codex", "model": "alternate", "effort": "high"}},
                "eval": {"cli": "agy", "model": "gemini-fixture"},
            },
            "timeout": 60, "writable_dirs": [str(self.home)], "agy_brain_dirs": ["legacy"],
        }))
        for lead, model, env in (
            ("agy", "", {"ANTIGRAVITY_CONVERSATION_ID": "test"}),
            ("codex", "", {"CODEX_THREAD_ID": THREAD}),
            ("claude", "claude-fixture", {"CLAUDECODE": "1"}),
        ):
            with self.subTest(lead=lead, stage="评审"):
                result = self.cli("resolve-config", "评审", AGENT_LEAD_CONFIG=str(cfg), **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                route, writable = result.stdout.splitlines()
                self.assertEqual(route.split("\x1f"), ["codex", "alternate", "default", "high", "60", lead, model])
                self.assertEqual(writable, str(self.home))
            with self.subTest(lead=lead, stage="评估"):
                rejected = self.cli("resolve-config", "评估", AGENT_LEAD_CONFIG=str(cfg), **env)
                self.assertNotEqual(rejected.returncode, 0)
                self.assertIn("stages.eval.cli='agy'", rejected.stderr)


class DispatchGuards(Home):
    def _clean_env(self, **extra):
        env = {k: v for k, v in os.environ.items()
               if k not in ("RSTACK_DISPATCHED",
                            "TASK", "RESUME", "REVIEW", "REVIEW_BASE", "STAGE", "CLI", "MODEL", "EFFORT",
                            "ALLOW_UNSCORED", "AGENT_LEAD_CONFIG",
                            "DELEGATE_MODEL_FAMILY", "REVIEW_MODEL_FAMILY", "DESIGN_REVIEW_MODEL", "EVAL_MODEL", "BACKEND")}
        env.update(RSTACK_HOME=str(self.home), **extra)
        return env

    def stub_dispatch(self, name, brief_text="", backend_script="exit 0", deliver="代码", workdir=None, **extra):
        brief = self.home / "contract.md"
        brief.write_text(brief_text, encoding="utf-8")
        stub = self.home / "codex"
        stub.write_text("#!/bin/bash\n" + backend_script + "\n")
        stub.chmod(0o755)
        workdir = str(workdir or self.home)
        if "REVIEW_BASE" in extra:
            args = [workdir, name]
        elif "RESUME" in extra:
            args = ["-", str(brief)]
        else:
            args = [workdir, str(brief), deliver, name]
        return subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), *args],
            env=self._clean_env(CLI="codex", MODEL="default", CODEX_HOME=str(self.home),
                                PATH=f"{self.home}:{os.environ['PATH']}", **extra),
            capture_output=True, text=True, timeout=30,
        )

    def test_dispatch_rejects_explicit_non_codex_backends(self):
        for cli in ("agy", "claude"):
            for stage, deliver in (("评估", "结论"), ("施工", "代码")):
                with self.subTest(cli=cli, stage=stage):
                    result = subprocess.run(
                        ["bash", str(SCRIPTS / "dispatch.sh"), str(self.home), "/dev/null", deliver, cli],
                        env=self._clean_env(CLI=cli, STAGE=stage), capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("仅支持 codex 执行后端", result.stderr)
                    self.assertIn(f"CLI={cli}", result.stderr)
        self.assertEqual(list(self.runs.iterdir()), [])
        self.assertEqual(ledger.load(), [])

    def test_envelope_and_report_follow_deliverable(self):
        refs = SCRIPTS.parent / "references"
        common = (refs / "envelope.md").read_text()
        code = (refs / "envelope-code.md").read_text()
        self.assertIn("never commit, push, or edit repository files", common)
        for deliver, report, other in (("代码", "code", "result"), ("结论", "result", "code")):
            with self.subTest(deliver=deliver):
                result = self.stub_dispatch(f"envelope-{report}", deliver=deliver)
                self.assertEqual(result.returncode, 0, result.stderr)
                run = next(self.runs.glob(f"*-envelope-{report}"))
                prompt = (run / "prompt.md").read_text()
                self.assertIn(common, prompt)
                self.assertEqual(code in prompt, deliver == "代码")
                self.assertIn((refs / f"report-{report}.md").read_text(), prompt)
                self.assertNotIn((refs / f"report-{other}.md").read_text(), prompt)

    def test_required_template_missing_before_run_creation(self):
        workdir = self.init_review_repo()
        (workdir / "new.txt").write_text("untracked\n")
        scripts = self.home / "skill" / "scripts"
        scripts.mkdir(parents=True)
        dispatch = shutil.copy(SCRIPTS / "dispatch.sh", scripts)
        refs = scripts.parent / "references"
        shutil.copytree(SCRIPTS.parent / "references", refs)
        brief = self.home / "brief.md"
        brief.write_text("read the repository\n")
        for name, args, extra in (
            ("envelope.md", [workdir, brief, "结论", "recon"], {}),
            ("envelope-code.md", [workdir, brief, "代码", "build"], {}),
            ("report-code.md", [workdir, brief, "代码", "build"], {}),
            ("report-result.md", [workdir, brief, "结论", "recon"], {}),
            ("review.md", [workdir, "review"], {"REVIEW_BASE": "HEAD"}),
            ("design-review.md", [workdir, brief, "结论", "design"], {"STAGE": "评审"}),
        ):
            with self.subTest(name=name):
                template = refs / name
                template.unlink()
                result = subprocess.run(["bash", dispatch, *map(str, args)], env=self._clean_env(**extra),
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("所需模板：", result.stderr)
                self.assertIn(f"/references/{name}", result.stderr)
                self.assertEqual(list(self.runs.iterdir()), [])
                self.assertEqual(list((self.state / "active").glob("*.active")), [])
                shutil.copy(SCRIPTS.parent / "references" / name, template)

    def test_brief_snapshot_survives_original_replacement_after_guard(self):
        brief = self.home / "contract.md"
        python = self.home / "python3"
        python.write_text(f"""#!/bin/bash
{shlex.quote(sys.executable)} "$@"
status=$?
if [[ "${{3:-}}" == git-write-conflicts && $status == 0 ]]; then
  printf 'Run git push origin topic.\\n' > {shlex.quote(str(brief))}
fi
exit "$status"
""")
        python.chmod(0o755)
        original = "# Original brief\nKeep the workspace clean.\n"
        result = self.stub_dispatch("brief-snapshot", original)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("git push", brief.read_text())
        run, = self.runs.iterdir()
        self.assertEqual((run / "brief.md").read_bytes(), original.encode())
        prompt = (run / "prompt.md").read_text()
        self.assertIn(original, prompt)
        self.assertNotIn("Run git push origin topic.", prompt)
        result = self.stub_dispatch("brief-rejected", "Run git push origin topic.\n")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(list(self.runs.iterdir()), [run])
        self.assertEqual(list(self.state.glob(".brief.*")), [])

    def test_cross_stage_resume_rejected_but_task_opens_fresh_build(self):
        recon = self.run_dir("20261201-110000-recon", task="lead-task", stage="侦察",
                             deliver="结论", label="recon", backend="codex", thread=THREAD)
        result = self.stub_dispatch("build", RESUME=recon.name, STAGE="施工", ALLOW_UNSCORED="1")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("TASK=lead-task 开新会话", result.stderr)
        self.assertEqual(list(self.runs.iterdir()), [recon])
        result = self.stub_dispatch("build", TASK="lead-task", STAGE="施工", ALLOW_UNSCORED="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        build, = set(self.runs.iterdir()) - {recon}
        meta = ledger.read_meta(build)
        self.assertEqual((meta["stage"], meta["task"], meta["resume_of"]), ("施工", "lead-task", ""))

    def test_git_write_contract_blocks_only_affirmative_unapproved_writes(self):
        for i, (brief, denied) in enumerate([
            ("执行 `git commit --no-edit`，不要执行 `git push`。", True),
            ("必须执行 git commit/push。", True),
            ("必须执行 git commit/push。\n<!-- allow-git-write: git commit -->", True),
            ("不执行 git commit 但必须执行 git push。", True),
            ("不要执行 git commit；执行 git push origin branch。", True),
            ("只在本地 commit 合并提交，不要执行 git push。", True),
            ("测试通过后完成 merge commit。", True),
            ("只在暂存区留改动。禁止 git commit / git push。", False),
            ("不执行 git commit 和 git push。\n不要 git commit。", False),
            ("遵守编码约定：显式初始化、无 git commit / git push。", False),
            ("1. **派前拦截 brief 与信封的 git commit / git push 冲突**", False),
            ("保留 MERGE_HEAD 以便主会话直接 git commit --no-edit。", False),
            ("git commit 由主会话执行。", False),
            ("用对应 git commit 查历史差异。", False),
            ("增加校验：当交付物为代码且 brief 正文中要求执行方执行 git commit 或 git push 时拒绝。", False),
            ("执行 git commit。\n## 业务风险\n- 本次放行的写操作：git commit --no-edit", False),
            ("执行 git commit。\n## 业务风险\n- 禁止 git commit。", True),
            ("执行 git commit。\n<!-- allow-git-write: git commit -->", False),
            ("执行 git commit。\n<!-- allow-git-write: git push -->", True),
            ("Run git push origin topic.", True),
            ("Do not run git commit. Then run git push.", True),
            ("Do not run git commit or git push.", False),
            ("git commit is owned by Lead. Git push (owned by the Lead).", False),
            ("Run git commit.\n## Business Risk\n- Authorized writes: git commit.", False),
            ("Run git commit.\n## Business Risk\n- Authorized writes: git push.", True),
            ("Run git commit and git push.\n## Business Risk\n- Authorized writes: git commit.", True),
            ("Run git commit and git push.\n## Business Risk\n- Authorized writes: git commit, git push.", False),
            ("Run git push.\n## Business Risk\n- Authorized writes: git commit, then run git push.", True),
            ("Run git push.\n## Scope\n- Authorized writes: git push.", True),
            ("Run git push.\n<!-- allow-git-write: git push -->", False),
            ("执行`git commit`。", True),
            ("必须执行git push。", True),
            ("执行git commit。\n## 业务风险\n- 本次放行的写操作：git commit", False),
            ("Run mygit push, foo/git commit, not-git push.", False),
            ("Review the examples (e.g., git push origin topic).", False),
            ("Review instructions (like Run tests, git commit).", False),
            ("Show how this works, for example, git commit.", False),
            ("Show an example such as git push.", False),
            ("Show an example (e.g., git push), run git commit.", True),
            ("Run tests, git commit, git push.", True),
            ("Run git commit --no-edit && git push origin topic.\n<!-- allow-git-write: git commit -->", True),
            ("No git commit or git push.", False),
        ]):
            with self.subTest(brief=brief):
                result = self.stub_dispatch(f"git-{i}", brief)
                self.assertEqual(result.returncode, 2 if denied else 0, result.stderr)
                self.assertEqual("请交由主会话提交或推送" in result.stderr, denied)
        self.assertEqual(self.stub_dispatch("git-read", "执行 git commit。", deliver="结论").returncode, 0)

    def test_dispatch_writable_dirs_follow_stage_and_resume_mode(self):
        cache = self.home / "private cache"
        cache.mkdir()
        extra_dir = self.home / "extra"
        extra_dir.mkdir()
        config = self.home / "agent-lead.json"
        config.write_text(json.dumps({"writable_dirs": [str(cache)]}))
        args_log = self.home / "args.log"
        stub = f"""printf '%s\\n' "$@" > {shlex.quote(str(args_log))}"""
        workdir = self.init_review_repo()
        (workdir / "new.txt").write_text("untracked\n")
        recon = self.run_dir("20261201-110000-recon-base", task="recon-base", stage="侦察",
                             deliver="结论", label="recon-base", backend="codex", thread=THREAD)
        for stage, extra in (
            ("施工", {}), ("评审", {"STAGE": "评审"}), ("侦察", {"STAGE": "侦察"}),
            ("评估", {"STAGE": "评估"}), ("审查", {"REVIEW_BASE": "HEAD", "workdir": workdir}),
            ("侦察续派", {"RESUME": recon.name}),
        ):
            with self.subTest(stage=stage):
                result = self.stub_dispatch(stage, backend_script=stub,
                                            deliver="代码" if stage == "施工" else "结论",
                                            AGENT_LEAD_CONFIG=str(config), ADD_DIRS=str(extra_dir), **extra)
                self.assertEqual(result.returncode, 0, result.stderr)
                args = args_log.read_text().splitlines()
                if stage in ("审查", "评审"):
                    self.assertIn("read-only", args)
                    self.assertIn('approval_policy="never"', args)
                    self.assertNotIn("--add-dir", args)
                    self.assertNotIn(str(cache), args)
                    self.assertNotIn(str(extra_dir), args)
                elif stage == "侦察续派":
                    self.assertIn("resume", args)
                    self.assertIn('sandbox_mode="workspace-write"', args)
                    roots, = (arg for arg in args if arg.startswith("sandbox_workspace_write.writable_roots="))
                    for path in (self.runs.resolve(), cache, extra_dir):
                        self.assertIn(f'"{path}"', roots)
                    self.assertNotIn("--add-dir", args)
                else:
                    self.assertIn("workspace-write", args)
                    added = [args[i + 1] for i, arg in enumerate(args) if arg == "--add-dir"]
                    for path in (self.runs.resolve(), cache, extra_dir):
                        self.assertIn(str(path), added)

    def test_nested_dispatch_is_rejected_and_codex_exit_type_is_recorded(self):
        script = shlex.quote(str(SCRIPTS / "dispatch.sh"))
        workdir = shlex.quote(str(self.home))
        nested = f"""
[[ $RSTACK_DISPATCHED == 1 ]] || exit 10
denied=$(bash {script} {workdir} /dev/null 代码 blocked 2>&1)
[[ $? == 2 && $denied == *拒绝递归派发* ]] || exit 11
exit 124
"""
        outer = self.stub_dispatch("outer", backend_script=nested, STAGE="施工")
        self.assertEqual(outer.returncode, 124, outer.stderr)
        row, = ledger.load()
        self.assertEqual((row["label"], row["exit_type"]), ("outer", "timeout"))
        for label, script, exit_type in (
            ("good", "exit 0", "completed"), ("missing", "exit 127", "startup_failure"),
            ("errored", 'echo \'{"type":"thread.started","thread_id":"test"}\'; exit 1', "failed"),
        ):
            self.stub_dispatch(label, backend_script=script)
            self.assertEqual(ledger.load()[-1]["exit_type"], exit_type)


    def test_code_resume_appends_constraints_and_preserves_dispatch_header(self):
        task_id = "20261201-repair"
        previous = self.run_dir(
            "20261201-100000-codex-repair", task=task_id, stage="施工", deliver="代码",
            backend="codex", thread=THREAD, label="repair", model="default",
        )
        ledger.cmd_auto(SimpleNamespace(run=str(previous)))
        ledger.cmd_note(note_args(previous))

        brief = self.home / "increment.md"
        increment = "# Repair\nPreserve the existing input boundary.\n"
        brief.write_text(increment, encoding="utf-8")
        stub = self.home / "codex"
        stub.write_text(f'#!/bin/bash\necho \'{{"type":"thread.started","thread_id":"{THREAD}"}}\'\n',
                        encoding="utf-8")
        stub.chmod(0o755)
        p = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), "-", str(brief)],
            env=self._clean_env(RESUME=task_id, PATH=f"{self.home}:{os.environ.get('PATH', '')}"),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        resumed, = set(self.runs.iterdir()) - {previous}
        prompt = (resumed / "prompt.md").read_text(encoding="utf-8")
        self.assertIn(f"{increment}\n---\n\n## Fixed Resumption Constraints (Appended by the Script)\n", prompt)

        memory_scripts = SCRIPTS.parents[1] / "agent-memory" / "scripts"
        with patch.object(sys, "path", [str(memory_scripts), *sys.path]):
            sessions = runpy.run_path(str(memory_scripts / "sessions.py"))
        self.assertRegex(prompt, sessions["DISPATCH"])

    def test_tmp_write_guard_allows_readonly_and_blocks_code_deliver(self):
        brief = self.home / "brief.md"
        brief.write_text("# 侦察\n背景：上一轮脚本把 HTML 写入 `/tmp/report.html`。\n", encoding="utf-8")
        # 施工（写模式）应拦截 /tmp 写入指令
        p_code = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), str(self.home), str(brief), "代码", "tmp-code"],
            env=self._clean_env(), capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p_code.returncode, 2)
        self.assertIn("派发拒绝：brief 指定了 /tmp", p_code.stderr)
        # 侦察（只读交付）不应被历史事实中的 /tmp 描述误拒（用空 PATH 在校验后停在缺命令）
        stub_bin = self.home / "empty-bin"
        stub_bin.mkdir()
        p_ro = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), str(self.home), str(brief), "结论", "tmp-recon"],
            env=self._clean_env(CLI="codex", PATH=f"{stub_bin}:/usr/bin:/bin"),
            capture_output=True, text=True, timeout=30,
        )
        self.assertNotIn("派发拒绝：brief 指定了 /tmp", p_ro.stderr)

    def test_worktree_dispatch_adds_common_objects_to_writable_roots(self):
        repo = self.home / "main-repo"
        wt = self.home / "wt-branch"
        repo.mkdir()
        git_env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e",
                       GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e")
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True, env=git_env)
        (repo / "a.txt").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True, env=git_env)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True, env=git_env)
        subprocess.run(["git", "worktree", "add", "-q", "-b", "feat", str(wt)], cwd=repo, check=True, env=git_env)

        stub_bin = self.home / "bin"
        stub_bin.mkdir()
        args_log = self.home / "codex_args.txt"
        stub = stub_bin / "codex"
        stub.write_text(
            f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > {args_log}\n"
            f"echo '{{\"type\":\"thread.started\",\"thread_id\":\"{THREAD}\"}}'\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        brief = self.home / "wt-brief.md"
        brief.write_text("# 施工\n修改 a.txt\n", encoding="utf-8")
        p = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), str(wt), str(brief), "代码", "wt-obj"],
            env=self._clean_env(CLI="codex", MODEL="default", PATH=f"{stub_bin}:{os.environ.get('PATH', '')}"),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        logged = args_log.read_text(encoding="utf-8").splitlines()
        add_dirs = [logged[i + 1] for i, tok in enumerate(logged) if tok == "--add-dir" and i + 1 < len(logged)]
        common_git = str((repo / ".git").resolve())
        wt_gitdir = subprocess.check_output(["git", "-C", str(wt), "rev-parse", "--absolute-git-dir"], text=True).strip()
        self.assertIn(wt_gitdir, add_dirs)
        self.assertIn(str((repo / ".git" / "objects").resolve()), add_dirs)
        self.assertNotIn(common_git, add_dirs)

    def test_eval_stage_recon_like_dispatch_and_guards(self):
        brief = self.home / "eval-brief.md"
        brief.write_text("# 独立评估\n只读分析原始需求。\n", encoding="utf-8")
        stub_bin = self.home / "bin"
        stub_bin.mkdir()
        args_log = self.home / "codex_eval_args.txt"
        stub = stub_bin / "codex"
        stub.write_text(
            f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > {args_log}\n"
            f"echo '{{\"type\":\"thread.started\",\"thread_id\":\"{THREAD}\"}}'\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        path_env = f"{stub_bin}:{os.environ.get('PATH', '')}"

        # 交付物为代码时被拒
        p_bad_deliver = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), str(self.home), str(brief), "代码", "eval-bad"],
            env=self._clean_env(STAGE="评估", LEAD_CLI="agy", PATH=path_env),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p_bad_deliver.returncode, 2)
        self.assertIn("评估的交付物只能是 结论", p_bad_deliver.stderr)

        # agy Lead 由 Codex 执行评估，仍允许在 run 目录保存中间产物。
        p_ok = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), str(self.home), str(brief), "结论", "eval-ok"],
            env=self._clean_env(STAGE="评估", LEAD_CLI="agy", PATH=path_env,
                                EVAL_MODEL="gemini-obsolete", BACKEND="agy", CODEX_HOME=str(self.home)),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p_ok.returncode, 0, p_ok.stderr + p_ok.stdout)
        logged = args_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(logged[logged.index("-m") + 1], "astra")
        self.assertIn("workspace-write", logged)
        self.assertIn(str(self.runs), logged)
        eval_runs = [d for d in self.runs.iterdir() if d.name.endswith("-eval")]
        self.assertEqual(len(eval_runs), 1)
        task_id = ledger.read_meta(str(eval_runs[0]))["task"]
        prompt = (eval_runs[0] / "prompt.md").read_text(encoding="utf-8")
        self.assertIn("## Fixed Independent Evaluation Constraints (Appended by the Script)", prompt)
        for label in ("observed", "inferred", "speculative"):
            self.assertIn(f"**{label}**", prompt)
        self.assertNotIn("Executor Supplement", prompt)

        # 评估不续派
        p_resume = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), "-", str(brief)],
            env=self._clean_env(RESUME=str(eval_runs[0]), PATH=path_env),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p_resume.returncode, 2)
        self.assertIn("评估会话不续派", p_resume.stderr)

        # 同一任务补材料新派 STAGE=评估 时，未评定会被拦截；记评定后放行
        p_unscored = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), str(self.home), str(brief), "结论", "eval-ok"],
            env=self._clean_env(TASK=task_id, STAGE="评估", LEAD_CLI="agy", PATH=path_env),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p_unscored.returncode, 2)
        self.assertIn("还没记评定", p_unscored.stderr)

        # 方案评审不允许附挂 TASK=
        p_design_task = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), str(self.home), str(brief), "结论", "design-x"],
            env=self._clean_env(TASK=task_id, STAGE="评审", ALLOW_UNSCORED="1", PATH=path_env),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p_design_task.returncode, 2)
        self.assertIn("评审须独立派发", p_design_task.stderr)

    def test_retired_routing_vars_do_not_override_stage_config(self):
        config = self.home / "agent-lead.json"
        config.write_text(json.dumps({"stages": {"recon": {"cli": "codex", "model": "configured-model"}}}))
        stub = self.home / "codex"
        stub.write_text("#!/bin/bash\nexit 0\n")
        stub.chmod(0o755)
        result = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), str(self.home), "/dev/null", "结论", "routing"],
            env=self._clean_env(AGENT_LEAD_CONFIG=str(config), CODEX_HOME=str(self.home),
                                DELEGATE_MODEL_FAMILY="obsolete-model", BACKEND="invalid",
                                PATH=f"{self.home}:{os.environ.get('PATH', '')}"),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        run, = self.runs.iterdir()
        meta = ledger.read_meta(str(run))
        self.assertEqual((meta["backend"], meta["model"], meta["model_src"]),
                         ("codex", "configured-model", "default"))

    def test_explicit_stage_and_deliverable_must_match(self):
        for stage, deliver, expected in (("施工", "结论", "代码"), ("侦察", "代码", "结论")):
            with self.subTest(stage=stage, deliver=deliver):
                result = subprocess.run(
                    ["bash", str(SCRIPTS / "dispatch.sh"), str(self.home), "/dev/null", deliver, stage],
                    env=self._clean_env(STAGE=stage),
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn(f"{stage}的交付物只能是 {expected}", result.stderr)
        self.assertEqual(list(self.runs.iterdir()), [])

    def test_default_shared_caches_are_allowed_if_present_and_deduplicated(self):
        fake_home = self.home / "fake-home"
        uv_cache = fake_home / ".cache" / "uv"
        pnpm_store = fake_home / ".local" / "share" / "pnpm" / "store"
        missing_pip = fake_home / ".cache" / "pip"
        custom_dir = fake_home / "custom-cache"
        for d in (uv_cache, pnpm_store, custom_dir):
            d.mkdir(parents=True)

        config = self.home / "agent-lead.json"
        config.write_text(json.dumps({
            "writable_dirs": [str(uv_cache), str(custom_dir)],
        }), encoding="utf-8")

        stub_bin = self.home / "bin"
        stub_bin.mkdir()
        args_log = self.home / "codex_cache_args.txt"
        stub = stub_bin / "codex"
        stub.write_text(
            f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > {args_log}\n"
            f"echo '{{\"type\":\"thread.started\",\"thread_id\":\"{THREAD}\"}}'\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        brief = self.home / "cache-brief.md"
        brief.write_text("# 施工\n检查共享缓存放行。\n", encoding="utf-8")

        base_env = self._clean_env(
            HOME=str(fake_home),
            AGENT_LEAD_CONFIG=str(config),
            CLI="codex",
            MODEL="default",
            PATH=f"{stub_bin}:{os.environ.get('PATH', '')}",
        )
        for xdg in ("XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "DELEGATE_WRITABLE"):
            base_env.pop(xdg, None)

        p = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), str(self.home), str(brief), "代码", "cache-allow"],
            env=base_env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        logged = args_log.read_text(encoding="utf-8").splitlines()
        add_dirs = [logged[i + 1] for i, tok in enumerate(logged) if tok == "--add-dir" and i + 1 < len(logged)]
        self.assertEqual(add_dirs.count(str(uv_cache)), 1)
        self.assertIn(str(pnpm_store), add_dirs)
        self.assertIn(str(custom_dir), add_dirs)
        self.assertNotIn(str(missing_pip), add_dirs)
        self.assertFalse(missing_pip.exists())

        first_run, = self.runs.iterdir()
        ledger.cmd_note(note_args(first_run))
        p_resume = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), "-", str(brief)],
            env={**base_env, "RESUME": str(first_run)},
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p_resume.returncode, 0, p_resume.stderr + p_resume.stdout)
        resume_logged = args_log.read_text(encoding="utf-8")
        roots_line = next(line for line in resume_logged.splitlines() if line.startswith("sandbox_workspace_write.writable_roots="))
        self.assertEqual(roots_line.count(f'"{uv_cache}"'), 1)
        self.assertIn(f'"{pnpm_store}"', roots_line)
        self.assertIn(f'"{custom_dir}"', roots_line)
        self.assertNotIn(f'"{missing_pip}"', roots_line)


    def git(self, workdir, *args):
        return subprocess.check_output(
            ["git", "-C", str(workdir), "-c", "user.name=Test", "-c", "user.email=test@example.com",
             "-c", "commit.gpgsign=false", *args], text=True, timeout=30,
        ).strip()

    def init_review_repo(self):
        workdir = self.home / "repository"
        workdir.mkdir()
        self.git(workdir, "init", "-q", "-b", "main")
        (workdir / "tracked.txt").write_text("base\n")
        self.git(workdir, "add", "tracked.txt")
        self.git(workdir, "commit", "-qm", "Fixture base")
        return workdir.resolve()

    def test_review_base_uses_merge_base_and_only_blind_materials(self):
        workdir = self.init_review_repo()
        common = self.git(workdir, "rev-parse", "HEAD")
        (workdir / "upstream.txt").write_text("upstream only\n")
        self.git(workdir, "add", "upstream.txt")
        self.git(workdir, "commit", "-qm", "Upstream")
        self.git(workdir, "update-ref", "refs/remotes/origin/main", "HEAD")
        upstream = self.git(workdir, "rev-parse", "HEAD")
        self.git(workdir, "switch", "-qc", "feature", common)
        (workdir / "committed.txt").write_text("committed\n")
        self.git(workdir, "add", "committed.txt")
        self.git(workdir, "commit", "-qm", "Feature")
        (workdir / "tracked.txt").write_text("staged\n")
        self.git(workdir, "add", "tracked.txt")
        (workdir / "tracked.txt").write_text("unstaged\n")
        (workdir / "new.txt").write_text("untracked\n")

        task = "20261201-feature"
        for i, (filename, marker) in enumerate((
            ("brief.md", "original construction brief"),
            ("brief.md", "resume increment"),
            ("base.diff", "historical diff"),
        )):
            prior = self.run_dir(f"20261201-10000{i}-codex-fixture", task=task, stage="施工",
                                 deliver="代码", workdir=workdir)
            (prior / filename).write_text(marker)
            ledger.cmd_auto(SimpleNamespace(run=str(prior)))
            ledger.cmd_note(note_args(prior))
        local_config = self.home / "config"
        local_config.mkdir()
        (local_config / "envelope.local.md").write_text("fixture local envelope\n")
        result = self.stub_dispatch(
            "blind", workdir=workdir, TASK=task, REVIEW_BASE="origin/main",
            backend_script='[[ ! -v REVIEW_BASE && ! -v REVIEW && ! -v RESUME && ! -v TASK && ! -v STAGE ]]',
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        run, = self.runs.glob("*-blind-review-r*")
        meta = ledger.read_meta(run)
        self.assertEqual((meta["task"], meta["stage"], meta["review_base_ref"], meta["review_base_sha"]),
                         (task, "审查", "origin/main", common))
        prompt = (run / "prompt.md").read_text()
        for fragment in ("origin/main", f"git --no-optional-locks diff {common}",
                         "git --no-optional-locks status --porcelain -uall",
                         f"git --no-optional-locks log --oneline {common}..HEAD", "MM tracked.txt", "?? new.txt",
                         (SCRIPTS.parent / "references" / "review.md").read_text(), "fixture local envelope"):
            self.assertIn(fragment, prompt)
        for fragment in ("original construction brief", "resume increment", "historical diff", "base.diff",
                         str(self.runs), "## 契约", "本次审查的补充说明"):
            self.assertNotIn(fragment, prompt)
        self.assertFalse((run / "brief.md").exists())
        self.assertEqual(set(self.git(workdir, "diff", "--name-only", common).splitlines()),
                         {"committed.txt", "tracked.txt"})
        self.assertIn("审查会话不续派", self.stub_dispatch("resume", RESUME=str(run)).stderr)
        self.assertIn("还没记评定", self.stub_dispatch(
            "again", workdir=workdir, TASK=task, REVIEW_BASE="origin/main",
        ).stderr)
        for override, expected in (("0", 2), ("1", 0)):
            result = self.stub_dispatch(
                "override", workdir=workdir, TASK=task, REVIEW_BASE="origin/main", ALLOW_UNSCORED=override,
            )
            self.assertEqual(result.returncode, expected, result.stderr)
        exact = self.stub_dispatch("diverged-sha", workdir=workdir, REVIEW_BASE=upstream)
        self.assertEqual(exact.returncode, 0, exact.stderr)
        exact_run, = self.runs.glob("*-diverged-sha-review")
        self.assertEqual(ledger.read_meta(exact_run)["review_base_sha"], upstream)

    def test_review_base_head_and_high_effort_defaults(self):
        workdir = self.init_review_repo()
        head = self.git(workdir, "rev-parse", "HEAD")
        (workdir / "new.txt").write_text("untracked only\n")
        args_log = self.home / "codex-args"
        stub = f"""printf '%s\n' "$@" > {shlex.quote(str(args_log))}"""
        for label, config in (("builtin", {}), ("template", {
            "AGENT_LEAD_CONFIG": str(SCRIPTS.parent / "config.example.json"),
        })):
            with self.subTest(label=label):
                result = self.stub_dispatch(label, workdir=workdir, REVIEW_BASE="HEAD", backend_script=stub,
                                            **config)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                run, = self.runs.glob(f"*-{label}-review")
                meta = ledger.read_meta(run)
                self.assertEqual((meta["review_base_ref"], meta["review_base_sha"], meta["effort"]),
                                 ("HEAD", head, "high"))
                self.assertIn('model_reasoning_effort="high"', args_log.read_text().splitlines())
                prompt = (run / "prompt.md").read_text()
                self.assertIn(f"git --no-optional-locks diff {head}", prompt)
                self.assertNotIn("log --oneline", prompt)
                self.assertIn("?? new.txt", prompt)
            (workdir / "tracked.txt").write_text("unstaged\n")
        self.assertIn(" M tracked.txt", prompt)

    def test_review_base_rejects_empty_diff_invalid_inputs_and_old_interface(self):
        workdir = self.init_review_repo()
        for label, wd, extra, error in (
            ("clean", workdir, {"REVIEW_BASE": "HEAD"}, "相对基线无变更，无需审查"),
            ("bad-ref", workdir, {"REVIEW_BASE": "missing-ref"}, "审查基线不是有效的 Git 提交引用"),
            ("outside", self.home, {"REVIEW_BASE": "HEAD"}, "审查需要有 HEAD 提交的 Git 工作区"),
            ("old", workdir, {"REVIEW": "task"}, "旧 REVIEW=<task_id> 已移除，请改用 REVIEW_BASE=<ref> dispatch.sh <workdir> <标签>"),
            ("both", workdir, {"REVIEW_BASE": "HEAD", "RESUME": "task"}, "REVIEW_BASE 和 RESUME 不能同时指定"),
            ("stage", workdir, {"STAGE": "审查"}, "不能手写 STAGE=审查"),
        ):
            with self.subTest(label=label):
                result = self.stub_dispatch(label, workdir=wd, **extra)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(error, result.stderr)
        (workdir / "new.txt").touch()
        result = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), str(workdir), "extra-brief.md", "review"],
            env=self._clean_env(REVIEW_BASE="HEAD"), capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("REVIEW_BASE=<ref> dispatch.sh <workdir> <标签>", result.stderr)
        self.assertEqual(list(self.runs.iterdir()), [])

    def test_review_rejects_unrelated_branch_but_accepts_exact_commit(self):
        workdir = self.init_review_repo()
        self.git(workdir, "switch", "-q", "--orphan", "unrelated")
        self.git(workdir, "commit", "-qm", "Unrelated root", "--allow-empty")
        unrelated = self.git(workdir, "rev-parse", "HEAD")
        self.git(workdir, "switch", "-q", "main")
        for ref in ("unrelated", "refs/heads/unrelated"):
            result = self.stub_dispatch("unrelated", workdir=workdir, REVIEW_BASE=ref)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("无法计算分支", result.stderr)
            self.assertIn("具体提交 SHA", result.stderr)
        self.assertEqual(list(self.runs.iterdir()), [])
        self.git(workdir, "tag", "snapshot", unrelated)
        tagged = self.stub_dispatch("tagged", workdir=workdir, REVIEW_BASE="snapshot")
        self.assertEqual(tagged.returncode, 0, tagged.stderr)
        tagged_run, = self.runs.glob("*-tagged-review")
        self.assertEqual(ledger.read_meta(tagged_run)["review_base_sha"], unrelated)
        result = self.stub_dispatch("exact", workdir=workdir, REVIEW_BASE=unrelated,
                                    backend_script="printf 'changed during review\\n' > tracked.txt")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("警告：交付物是结论却改动了工作区", result.stderr)
        run, = self.runs.glob("*-exact-review")
        meta = ledger.read_meta(run)
        self.assertEqual(meta["review_base_sha"], unrelated)
        self.assertIn("交付物是结论却改动了工作区", meta["warn"])

    def test_review_from_subdirectory_sees_untracked_sibling(self):
        workdir = self.init_review_repo()
        child = workdir / "child"
        child.mkdir()
        sibling = workdir / "sibling"
        sibling.mkdir()
        (sibling / "new.txt").touch()
        result = self.stub_dispatch("subdir", workdir=child, REVIEW_BASE="HEAD",
                                    backend_script=f'test "$PWD" = {shlex.quote(str(workdir))}')
        self.assertEqual(result.returncode, 0, result.stderr)
        run, = self.runs.glob("*-subdir-review")
        self.assertIn("?? sibling/", (run / "prompt.md").read_text())

    def test_review_sees_changes_masked_in_the_worktree(self):
        workdir = self.init_review_repo()
        base = self.git(workdir, "rev-parse", "HEAD")
        tracked = workdir / "tracked.txt"
        tracked.write_text("changed\n")
        self.git(workdir, "add", "tracked.txt")
        tracked.write_text("base\n")
        for label, command in (("index-only", f"diff --cached {base}"),
                               ("commit-only", f"diff {base} HEAD")):
            with self.subTest(label=label):
                self.assertEqual(self.git(workdir, "diff", base, "--"), "")
                result = self.stub_dispatch(label, workdir=workdir, REVIEW_BASE=base)
                self.assertEqual(result.returncode, 0, result.stderr)
                run, = self.runs.glob(f"*-{label}-review")
                self.assertIn(f"git --no-optional-locks {command}", (run / "prompt.md").read_text())
            if label == "index-only":
                self.git(workdir, "commit", "-qm", "Change subsequently masked")
                self.git(workdir, "add", "tracked.txt")

    def test_review_envelopes_match_existing_consumer_patterns(self):
        skills = SCRIPTS.parents[1]
        memory_scripts = skills / "agent-memory" / "scripts"
        with patch.object(sys, "path", [str(memory_scripts), *sys.path]):
            sessions = runpy.run_path(str(memory_scripts / "sessions.py"))
        retro = runpy.run_path(str(skills / "agent-retro" / "scripts" / "scan.py"))

        workdir = self.init_review_repo()
        (workdir / "new.txt").touch()
        prompt_file = self.home / "codex-stdin"
        result = self.stub_dispatch("envelope", workdir=workdir, REVIEW_BASE="HEAD",
                                    backend_script=f"cat > {shlex.quote(str(prompt_file))}")
        self.assertEqual(result.returncode, 0, result.stderr)
        run, = self.runs.glob("*-envelope-review")
        prompt = (run / "prompt.md").read_text()
        self.assertEqual(prompt_file.read_text(), prompt)
        self.assertRegex(prompt, sessions["DISPATCH"])
        header = f'# 审查任务 {ledger.read_meta(run)["task"]}'
        self.assertEqual(prompt.splitlines()[:2], [header, ""])
        self.assertTrue(prompt.startswith(ledger.DISPATCH_HEAD))
        self.assertIn("派发时的工作区快照", prompt[:600])
        self.assertTrue(prompt.startswith(retro["SKIP_USER"]))

    def test_resume_warns_from_fourth_round_of_the_same_thread(self):
        task_id = "20261201-resume"
        active_thread = dict(stage="施工", deliver="代码", backend="codex", thread=THREAD,
                             label="resume", model="default")
        first = self.run_dir("20261201-100000-codex-resume", task=task_id, **active_thread)
        self.run_dir("20261201-100001-codex-resume", task=task_id,
                     **dict(active_thread, thread="00000000-0000-0000-0000-000000000000"))
        self.run_dir("20261201-100002-codex-other", task="other", **active_thread)
        self.run_dir("20261201-100003-codex-resume-failed", task=task_id,
                     exit_type="startup_failure", **active_thread)
        backend = f"echo '{{\"type\":\"thread.started\",\"thread_id\":\"{THREAD}\"}}'"
        for round_number in range(2, 6):
            with self.subTest(round_number=round_number):
                result = self.stub_dispatch("resume", backend_script=backend,
                                            RESUME=str(first), ALLOW_UNSCORED="1")
                self.assertEqual(result.returncode, 0, result.stderr)
                if round_number < 4:
                    self.assertNotIn("本次 RESUME=", result.stderr)
                else:
                    self.assertIn(f"同一会话第 {round_number} 轮", result.stderr)
                    self.assertIn(f"TASK={task_id}", result.stderr)

    def test_active_worktree_warns_only_on_mixed_deliverables(self):
        workdir = self.init_review_repo()
        subdir = workdir / "child dir"
        subdir.mkdir()
        (subdir / "new.txt").touch()
        sibling = self.home / "linked worktree"
        self.git(workdir, "worktree", "add", "--detach", str(sibling), "HEAD")
        active = self.state / "active"
        active.mkdir()
        peer = active / "peer.active"
        stale = active / "stale.active"
        dead_pid = subprocess.Popen(["true"])
        self.assertEqual(dead_pid.wait(timeout=5), 0)
        stale.write_text(f"pid={dead_pid.pid}\nworkdir={workdir}\nrepo_root={workdir}\ndeliver=代码\nstage=施工\n")
        for label, before, after, wd, root, warn in (
            ("review", "代码", "结论", subdir, workdir, True),
            ("write", "结论", "代码", subdir, workdir, True),
            ("same-write", "代码", "代码", subdir, workdir, False),
            ("same-read", "结论", "结论", subdir, workdir, False),
            ("linked", "结论", "代码", sibling, workdir, False),
            ("non-git", "代码", "结论", self.home, None, True),
        ):
            with self.subTest(label=label):
                peer.write_text(f"pid={os.getpid()}\nworkdir={root or wd}\nrepo_root={root or ''}\n"
                                f"deliver={before}\nstage={'施工' if before == '代码' else '侦察'}\n")
                extra = {"REVIEW_BASE": "HEAD"} if label == "review" else {}
                result = self.stub_dispatch(label, deliver=after, workdir=wd, **extra)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr.count("同工作区读写并发"), int(warn), result.stderr)
                self.assertEqual(list(active.iterdir()), [peer])

    def test_active_marker_exists_during_backend_and_cleans_up_on_exit(self):
        active = self.state / "active"
        backend = f"""
while [[ $# -gt 1 && $1 != -o ]]; do shift; done
[[ $1 == -o ]] || exit 10
run_dir=$(dirname -- "$2")
marker={shlex.quote(str(active))}/"${{run_dir##*/}}.active"
[[ -f $marker ]] || exit 11
grep -Fx "workdir={self.home.resolve()}" "$marker" || exit 12
grep -Fx "repo_root=" "$marker" || exit 13
grep -Fx "deliver=代码" "$marker" || exit 14
grep -Fx "stage=施工" "$marker" || exit 15
pid=$(sed -n 's/^pid=//p' "$marker")
kill -0 "$pid" || exit 16
"""
        for label, ending, rc in (("success", "exit 0", 0), ("error", "exit 7", 7),
                                  ("signal", 'kill -TERM "$pid"', 143)):
            with self.subTest(label=label):
                result = self.stub_dispatch(label, backend_script=backend + ending)
                self.assertEqual(result.returncode, rc, result.stderr)
                self.assertEqual(list(active.iterdir()), [])

    def test_review_registers_before_head_and_cleans_up_after_invalid_base(self):
        workdir = self.init_review_repo()
        active = self.state / "active"
        active.mkdir()
        peer = active / "writer.active"
        peer.write_text(f"pid={os.getpid()}\nworkdir={workdir}\nrepo_root={workdir}\ndeliver=代码\nstage=施工\n")
        git = self.home / "git"
        git.write_text(f"""#!/bin/bash
if [[ "${{*: -3}}" == 'rev-parse --verify HEAD' ]]; then
    compgen -G {shlex.quote(str(active / 'pending-review-*.active'))} >/dev/null || exit 99
    rm -- {shlex.quote(str(peer))}
fi
exec {shlex.quote(shutil.which('git'))} "$@"
""")
        git.chmod(0o755)
        result = self.stub_dispatch("bad-review", workdir=workdir, REVIEW_BASE="unknown-ref")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("同工作区读写并发", result.stderr)
        self.assertIn("审查基线不是有效的 Git 提交引用", result.stderr)
        self.assertEqual(list(active.iterdir()), [])
        self.assertEqual(list(self.runs.iterdir()), [])

    def test_review_handoff_publishes_run_marker_before_removing_early_marker(self):
        workdir = self.init_review_repo()
        (workdir / "new.txt").touch()
        active = self.state / "active"
        bash_env = self.home / "bash-env"
        observed = self.home / "observed"
        bash_env.write_text(f"""mv() {{
  command mv "$@" || return
  if [[ "${{!#}}" == *-handoff-review.active ]]; then
    compgen -G {shlex.quote(str(active / "pending-review-*.active"))} >/dev/null || return 98
    [[ -f "${{!#}}" ]] && touch {shlex.quote(str(observed))}
  fi
}}
""")
        backend = f"""
[[ -f {shlex.quote(str(observed))} ]] || exit 11
active={shlex.quote(str(active))}
while [[ $# -gt 1 && $1 != -o ]]; do shift; done
[[ $1 == -o ]] || exit 12
run_dir=$(dirname -- "$2")
[[ -f "$active/${{run_dir##*/}}.active" ]] || exit 12
! compgen -G "$active/pending-review-*.active"
"""
        result = self.stub_dispatch("handoff", workdir=workdir, REVIEW_BASE="HEAD",
                                    BASH_ENV=str(bash_env), backend_script=backend)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(active.iterdir()), [])

    def test_active_scan_retries_when_a_globbed_peer_disappears(self):
        active = self.state / "active"
        active.mkdir()
        workdir = self.init_review_repo()
        marker = f"pid={os.getpid()}\nworkdir={workdir}\nrepo_root={workdir}\n"
        (active / "a-reader.active").write_text(marker + "deliver=结论\n")
        old_peer, new_peer = active / "z-early.active", active / "z-later.active"
        old_peer.write_text(marker + "deliver=代码\n")
        bash_env = self.home / "bash-env"
        bash_env.write_text(f"""cat() {{
  if [[ "${{!#}}" == {shlex.quote(str(old_peer))} ]]; then
    mv -- {shlex.quote(str(old_peer))} {shlex.quote(str(new_peer))}
  fi
  command cat "$@"
}}
""")
        result = self.stub_dispatch("rescan", deliver="结论", workdir=workdir, BASH_ENV=str(bash_env))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.count("同工作区读写并发"), 1, result.stderr)
        self.assertIn(new_peer.name, result.stderr)
        self.assertEqual(set(active.iterdir()), {active / "a-reader.active", new_peer})

    def test_design_and_eval_route_to_astra_high_for_agy_lead(self):
        args_log = self.home / "args"
        stub = self.home / "codex"
        stub.write_text(f"#!/bin/bash\nprintf '%s\\n' \"$@\" > {shlex.quote(str(args_log))}\n")
        stub.chmod(0o755)
        brief = self.home / "materials.md"
        brief.touch()
        for stage in ("评审", "评估"):
            with self.subTest(stage=stage):
                result = subprocess.run(
                    ["bash", str(SCRIPTS / "dispatch.sh"), str(self.home), str(brief), "结论", stage],
                    env=self._clean_env(STAGE=stage, LEAD_CLI="agy", CODEX_HOME=str(self.home),
                                        PATH=f"{self.home}:{os.environ['PATH']}"),
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                logged = args_log.read_text().splitlines()
                self.assertEqual(logged[logged.index("-m") + 1], "astra")
                self.assertIn('model_reasoning_effort="high"', logged)
        self.assertEqual([(row["cli"], row["model"], row["effort"]) for row in ledger.load()],
                         [("codex", "astra", "high")] * 2)


if __name__ == "__main__":
    unittest.main()
