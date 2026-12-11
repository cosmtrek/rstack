"""agent-lead 台账与派发的回归测试：python3 -I -m unittest discover -s skills/agent-lead/tests"""
import json
import os
from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()
