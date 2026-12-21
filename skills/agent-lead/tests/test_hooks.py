"""hooks 安装与跨端发现的回归测试：python3 -IB -m unittest discover -s skills/agent-lead/tests"""
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

sys.dont_write_bytecode = True
HOOKS_DIR = Path(__file__).resolve().parents[3] / "hooks"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, HOOKS_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


install_hooks = _load("install_hooks")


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
