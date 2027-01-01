from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from grant_inbox import grant, grant_agy, main

INBOX = "/srv/rstack/memory/inbox"


def roots(text):
    return tomllib.loads(text)["sandbox_workspace_write"]["writable_roots"]


class GrantInboxTests(unittest.TestCase):
    def test_empty_config_gets_table(self):
        self.assertEqual(roots(grant("", INBOX)), [INBOX])

    def test_appends_table_and_keeps_existing_settings(self):
        text = '[features]\nhooks = true'
        updated = grant(text, INBOX)
        self.assertEqual(roots(updated), [INBOX])
        self.assertTrue(tomllib.loads(updated)["features"]["hooks"])

    def test_table_without_roots_gets_key(self):
        text = '[sandbox_workspace_write]\nnetwork_access = true\n\n[tui]\nx = 1\n'
        updated = grant(text, INBOX)
        self.assertEqual(roots(updated), [INBOX])
        self.assertTrue(tomllib.loads(updated)["sandbox_workspace_write"]["network_access"])

    def test_existing_roots_are_kept(self):
        text = '[sandbox_workspace_write]\nwritable_roots = ["/srv/a", ]\n'
        self.assertEqual(roots(grant(text, INBOX)), ["/srv/a", INBOX])

    def test_already_granted_is_unchanged(self):
        text = f'[sandbox_workspace_write]\nwritable_roots = ["{INBOX}"]\n'
        self.assertIsNone(grant(text, INBOX))

    def test_multiline_array_is_refused(self):
        text = '[sandbox_workspace_write]\nwritable_roots = [\n  "/srv/a",\n]\n'
        with self.assertRaises(SystemExit):
            grant(text, INBOX)

    def test_multiline_array_does_not_match_the_following_table(self):
        text = '[sandbox_workspace_write]\nwritable_roots = [\n  "/srv/a",\n]\n[other]\nwritable_roots = []\n'
        with self.assertRaisesRegex(SystemExit, "不是单行数组"):
            grant(text, INBOX)
        self.assertEqual(tomllib.loads(text)["other"]["writable_roots"], [])

    def test_failed_replace_preserves_config_and_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.toml"
            original = '[features]\nhooks = true\n'
            config.write_text(original)
            with patch.object(sys, "argv", ["grant_inbox.py", INBOX, str(config)]):
                with patch("grant_inbox.os.replace", side_effect=OSError("interrupted")) as replace:
                    with self.assertRaisesRegex(OSError, "interrupted"):
                        main()
                self.assertEqual(Path(replace.call_args.args[0]).parent, config.parent)
                self.assertEqual(config.read_text(), original)
                self.assertEqual(config.with_suffix(".toml.bak-agent-memory").read_text(), original)
                self.assertEqual(list(config.parent.glob(".config-*")), [])
                main()
            self.assertEqual(roots(config.read_text()), [INBOX])
            self.assertEqual(config.with_suffix(".toml.bak-agent-memory").read_text(), original)


class GrantAgyTests(unittest.TestCase):
    def test_adds_rules_and_keeps_settings(self):
        settings = {"model": "m", "permissions": {"allow": ["command(gh pr list)"]}}
        updated = grant_agy(settings, "/srv/rstack/memory")
        self.assertEqual(updated["model"], "m")
        self.assertEqual(updated["permissions"]["allow"][0], "command(gh pr list)")
        self.assertIn("command(rstack-memory note)", updated["permissions"]["allow"])
        self.assertNotIn("command(rstack-memory report)", updated["permissions"]["allow"])
        self.assertIn("read_file(/srv/rstack/memory)", updated["permissions"]["allow"])

    def test_second_grant_is_noop(self):
        settings = grant_agy({}, "/srv/rstack/memory")
        self.assertIsNone(grant_agy(settings, "/srv/rstack/memory"))


if __name__ == "__main__":
    unittest.main()
