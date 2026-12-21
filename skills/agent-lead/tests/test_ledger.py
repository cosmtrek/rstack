"""agent-lead 台账与派发的回归测试：python3 -I -m unittest discover -s skills/agent-lead/tests"""
import json
import os
from pathlib import Path
import runpy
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
import timing  # noqa: E402

assert ledger.LEDGER.startswith(_SANDBOX.name), ledger.LEDGER

ZERO_TOKENS = {"sessions": 0, "in": 0, "cached": 0, "out": 0, "by_host": {}}
ZERO_EVENTS = {"cmds": 0, "fail": 0, "env": 0, "env_samples": [], "in": 0, "cached": 0, "out": 0}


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
                patch.object(ledger, "main_session_tokens", return_value=ZERO_TOKENS), \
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

    def test_parallelism_uses_stage_lead_and_strict_overlap_groups(self):
        rows = [
            rec("20261202-100000-a", "a", stage="侦察", secs=10, req="topic", lead_model="one"),
            rec("20261202-100005-b", "b", stage="侦察", secs=10, req="topic", lead_model="two"),
            rec("20261202-100013-c", "c", stage="侦察", secs=5, lead_model="two"),
            rec("20261202-100016-review", "c", stage="评审", secs=5),
            rec("20261202-100017-invalid", "d", stage="侦察", secs=0),
            rec("20261202-100018-smoke", "e", stage="侦察", secs=700, label="smoke-check"),
            rec("20261202-100018-decision", "f", stage="侦察", secs=700, decision="skip"),
        ]
        p = self.report(rows, self.W1)["efficiency"]["parallelism"]
        self.assertEqual(p["by_stage"]["侦察"], dict(
            runs=3, overlapped_runs=2, same_req_overlapped_runs=2, effective_concurrency=1.39,
            parallel_time_share=0.389, peak=2))
        self.assertEqual(p["by_stage"]["评审"]["overlapped_runs"], 0)
        self.assertEqual(p["all"]["effective_concurrency"], 1.43)
        self.assertEqual(p["by_lead"]["one"]["侦察"]["peak"], 1)
        self.assertEqual(p["by_lead"]["two"]["侦察"]["overlapped_runs"], 0)
        self.assertIsNone(p["by_stage"]["施工"]["effective_concurrency"])

    def test_serial_candidates_and_snapshot_scope(self):
        rows = [
            rec("20261202-100000-a", "a", secs=600, req="topic"),
            rec("20261202-101000-b", "b", secs=600, req="topic"),
            rec("20261202-102500-c", "c", secs=600, req="topic", resume_of="b"),
            rec("20261202-110000-d", "d", stage="侦察", secs=300),
            rec("20261202-110600-e", "e", stage="侦察", secs=300),
            rec("20261202-111059-f", "f", stage="侦察", secs=1),
        ]
        with tempfile.TemporaryDirectory() as tmp, patch.object(ledger, "RUNS", tmp):
            run = Path(tmp, rows[0]["run"])
            run.mkdir()
            (run / "base.status").write_text(" M apps/server/old.py\n")
            (run / "after.status").write_text(
                " M apps/server/old.py\n?? apps/web/new.py\n M apps/mobile/new.py\n M README.md\n")
            p = self.report(rows, self.W1)["efficiency"]["parallelism"]
        self.assertEqual(p["by_stage"]["施工"], dict(
            runs=3, overlapped_runs=0, same_req_overlapped_runs=0,
            effective_concurrency=1.0, parallel_time_share=0.0, peak=1))
        candidates = p["serial_candidates"]
        self.assertEqual([r["run"] for r in candidates["long_solo_recon"]], [rows[3]["run"]])
        pairs = candidates["serial_multi_exec"]
        self.assertEqual([(r["first_run"], r["second_run"], r["gap_secs"]) for r in pairs],
                         [(rows[0]["run"], rows[1]["run"], 0)])
        self.assertEqual((pairs[0]["req"], pairs[0]["match"]), ("topic", "req"))
        self.assertEqual([(r["run"], r["areas"]) for r in candidates["wide_solo_exec"]],
                         [(rows[0]["run"], ["apps/mobile", "apps/web"])])

    def test_wide_solo_exec_requires_paired_snapshots(self):
        rows = [rec("20261202-100000-a", "a", secs=600)]
        with tempfile.TemporaryDirectory() as tmp, patch.object(ledger, "RUNS", tmp):
            run = Path(tmp, rows[0]["run"])
            run.mkdir()
            (run / "after.status").write_text(" M apps/web/new.py\n M apps/mobile/old.py\n")
            old = "diff --git a/apps/mobile/old.py b/apps/mobile/old.py\n"
            new = "diff --git a/apps/web/new.py b/apps/web/new.py\n"
            (run / "base.diff").write_text(old)
            (run / "after.diff").write_text(old + new)

            def areas():
                p = self.report(rows, self.W1)["efficiency"]["parallelism"]
                return [r["areas"] for r in p["serial_candidates"]["wide_solo_exec"]]

            self.assertEqual(areas(), [])
            (run / "base.diff").unlink()
            self.assertEqual(areas(), [])
            (run / "base.status").write_text("")
            self.assertEqual(areas(), [["apps/mobile", "apps/web"]])

    def test_serial_pair_by_workdir_preserves_each_req(self):
        for second_req in ("topic-b", ""):
            with self.subTest(second_req=second_req):
                rows = [rec("20261202-100000-a", "a", secs=600, req="topic-a", workdir="repo"),
                        rec("20261202-101100-b", "b", secs=600, req=second_req, workdir="repo")]
                p = self.report(rows, self.W1)["efficiency"]["parallelism"]
                pair, = p["serial_candidates"]["serial_multi_exec"]
                self.assertEqual((pair["req"], pair["first_req"], pair["second_req"], pair["match"]),
                                 (None, "topic-a", second_req or None, "workdir"))


class TimingFanout(Home):
    def write_transcript(self, path, rows):
        path.parent.mkdir(parents=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def analyze(self, until=float("inf")):
        brain = self.home / "brain"
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.home), CODEX_HOME=str(self.home),
                        GEMINI_HOME=str(self.home), AGY_BRAIN_DIRS=str(brain)), \
                patch.object(timing.ledger, "RUNS", str(self.runs)), \
                patch.object(timing.ledger, "LEDGER", str(self.state / "records.jsonl")), \
                patch.object(timing.ledger, "configured_agy_brains", return_value=[]):
            return timing.analyze(0, until)

    def test_agy_planner_steps_distinguish_fanout_from_single_dispatches(self):
        def call(cmd):
            return {"name": "run_command", "args": {"CommandLine": cmd}}

        def planner(step, *commands):
            return dict(type="PLANNER_RESPONSE", step_index=step, created_at="2026-12-02T10:00:00Z",
                        model="example-model", tool_calls=[call(cmd) for cmd in commands])

        recon = '"$DG/dispatch.sh" . "brief file.md" 结论 sample'
        execute = 'STAGE="施工" RESUME=sample "$DG/dispatch.sh" - brief.md'
        review = 'STAGE=评审 "$DG/dispatch.sh" . brief.md 结论 review'
        batch = planner(1, recon, recon + "-two")
        self.write_transcript(self.home / "brain/example/.system_generated/logs/transcript_full.jsonl",
                              [batch, batch, planner(2, recon), planner(3, execute, review)])
        result = self.analyze()
        f = result["fanout"]
        self.assertEqual(f["recon"], dict(turns=2, parallel_turns=1, fanout_rate=0.5, max_fanout=2))
        self.assertEqual(f["exec"], dict(turns=1, parallel_turns=0, fanout_rate=0.0, max_fanout=1))
        self.assertEqual(f["all"], dict(turns=3, parallel_turns=2, fanout_rate=2/3, max_fanout=2))
        self.assertEqual(f["by_lead"]["agy/example-model"], {"recon": f["recon"], "exec": f["exec"]})
        self.assertEqual(result["dispatched_sessions"], 1)

    def test_eval_stage_excluded_from_recon_and_exec_fanout(self):
        def call(cmd):
            return {"name": "run_command", "args": {"CommandLine": cmd}}

        ev_run = self.run_dir("20261202-100000-agy-second-opinion-eval", task="20261202-second-opinion",
                              stage="评估", deliver="结论", label="second-opinion")
        ledger.cmd_auto(SimpleNamespace(run=str(ev_run)))
        ledger.cmd_note(note_args(ev_run))

        evaluate = 'STAGE=评估 "$DG/dispatch.sh" . brief.md 结论 second-opinion'
        step = dict(type="PLANNER_RESPONSE", step_index=1, created_at="2026-12-02T10:00:00Z",
                    model="example-model", tool_calls=[call(evaluate), call(evaluate + "-b")])
        self.write_transcript(self.home / "brain/example/.system_generated/logs/transcript_full.jsonl", [step])
        res = self.analyze()
        f = res["fanout"]
        self.assertEqual(f["recon"], dict(turns=0, parallel_turns=0, fanout_rate=None, max_fanout=0))
        self.assertEqual(f["exec"], dict(turns=0, parallel_turns=0, fanout_rate=None, max_fanout=0))
        self.assertEqual(f["all"], dict(turns=1, parallel_turns=1, fanout_rate=1.0, max_fanout=2))
        self.assertEqual(res["dispatches"], [])

    def test_agy_fanout_uses_model_at_each_planning_step(self):
        recon = {"name": "run_command", "args": {"CommandLine": "dispatch.sh . brief.md 结论 sample"}}
        rows = [dict(type="PLANNER_RESPONSE", step_index=i, created_at=f"2026-12-02T10:00:0{i}Z",
                     model=model, tool_calls=[recon] * count)
                for i, model, count in [(1, "model-a", 2), (2, "model-b", 1), (3, "model-c", 1)]]
        self.write_transcript(self.home / "brain/example/.system_generated/logs/transcript_full.jsonl", rows)
        leads = self.analyze(timing._iso_ts(rows[2]["created_at"]))["fanout"]["by_lead"]
        self.assertEqual(set(leads), {"agy/model-a", "agy/model-b"})
        self.assertEqual(leads["agy/model-a"]["recon"], dict(
            turns=1, parallel_turns=1, fanout_rate=1.0, max_fanout=2))
        self.assertEqual(leads["agy/model-b"]["recon"], dict(
            turns=1, parallel_turns=0, fanout_rate=0.0, max_fanout=1))

    def test_single_shell_call_with_chained_dispatches_counts_once(self):
        cmd = "dispatch.sh . brief.md 结论 sample"
        rows = [dict(type="assistant", timestamp=f"2026-12-02T10:00:0{i}Z", message=dict(
            id=f"message-{i}", content=[dict(type="tool_use", name="Bash",
                                              input=dict(command=f"{cmd} {sep} {cmd}-two"))]))
                for i, sep in enumerate((";", "&&"))]
        self.write_transcript(self.home / "projects/example/session.jsonl", rows)
        fanout = self.analyze()["fanout"]
        for key in ("recon", "all"):
            self.assertEqual(fanout[key], dict(turns=2, parallel_turns=0, fanout_rate=0.0, max_fanout=1))

    def test_claude_message_ids_and_codex_call_boundaries(self):
        cmd = '"$DG/dispatch.sh" . brief.md 代码 sample'

        def claude(message_id, second):
            return dict(type="assistant", timestamp=f"2026-12-02T10:00:{second:02}Z",
                        message=dict(id=message_id, content=[dict(
                            type="tool_use", name="Bash", input=dict(command=cmd))]))

        def codex(second, kind, **payload):
            return dict(type="response_item", timestamp=f"2026-12-02T10:00:{second:02}Z",
                        payload=dict(type=kind, **payload))

        def call(second):
            return codex(second, "function_call", name="exec_command", arguments=json.dumps({"cmd": cmd}))

        self.write_transcript(self.home / "projects/example/session.jsonl",
                              [claude("first", 0), claude("first", 1), claude("second", 1)])
        self.write_transcript(self.home / "sessions/rollout-example.jsonl", [
            call(0), call(1), codex(1, "function_call_output"), call(1),
            codex(1, "function_call_output"), call(3),
        ])
        f = self.analyze()["fanout"]
        self.assertEqual(f["by_lead"]["claude/claude"]["exec"], dict(
            turns=2, parallel_turns=1, fanout_rate=0.5, max_fanout=2))
        self.assertEqual(f["by_lead"]["codex/codex"]["exec"], dict(
            turns=2, parallel_turns=1, fanout_rate=0.5, max_fanout=3))


class DispatchTaskId(Home):
    def dispatch(self, label, task=None):
        env = {k: v for k, v in os.environ.items() if k not in ("RSTACK_DISPATCHED", "TASK", "RESUME", "REVIEW", "STAGE")}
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
        env = {k: v for k, v in os.environ.items() if k not in ("RSTACK_DISPATCHED", "TASK", "RESUME", "REVIEW", "STAGE")}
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
        self.assertIn("--gap-detail", self.cli("note-cmd", str(self.run)).stdout)
        self.assertEqual(self.cli("scored", str(self.runs / "no-such-run")).returncode, 0)
        ledger.cmd_note(note_args(self.run))
        self.assertEqual(self.cli("scored", str(self.run)).returncode, 0)

    def test_resume_and_task_refuse_unscored_previous_round(self):
        for extra in ({"RESUME": "20261201-login"}, {"TASK": "20261201-login"}):
            p = self.dispatch(**extra)
            self.assertEqual(p.returncode, 2, extra)
            self.assertIn("还没记评定", p.stderr)
            p = self.dispatch(**extra, ALLOW_UNSCORED="1")
            self.assertIn("brief 不存在", p.stderr, extra)
        ledger.cmd_note(note_args(self.run, "stop", cause="env"))
        for extra in ({"RESUME": "20261201-login"}, {"TASK": "20261201-login"}):
            self.assertIn("brief 不存在", self.dispatch(**extra).stderr, extra)


class DispatchGuards(Home):
    def _clean_env(self, **extra):
        env = {k: v for k, v in os.environ.items()
               if k not in ("RSTACK_DISPATCHED", "TASK", "RESUME", "REVIEW", "STAGE", "CLI", "MODEL", "AGENT_LEAD_CONFIG")}
        env.update(RSTACK_HOME=str(self.home), **extra)
        return env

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

        # Lead=agy 时异构切到 codex，采用类侦察 workspace-write 允许在 run 目录保存中间产物
        p_ok = subprocess.run(
            ["bash", str(SCRIPTS / "dispatch.sh"), str(self.home), str(brief), "结论", "eval-ok"],
            env=self._clean_env(STAGE="评估", LEAD_CLI="agy", PATH=path_env),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p_ok.returncode, 0, p_ok.stderr + p_ok.stdout)
        logged = args_log.read_text(encoding="utf-8").splitlines()
        self.assertIn("workspace-write", logged)
        self.assertIn(str(self.runs), logged)
        eval_runs = [d for d in self.runs.iterdir() if d.name.endswith("-eval")]
        self.assertEqual(len(eval_runs), 1)
        task_id = ledger.read_meta(str(eval_runs[0]))["task"]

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


if __name__ == "__main__":
    unittest.main()
