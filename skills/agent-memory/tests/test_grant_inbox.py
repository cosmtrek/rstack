from pathlib import Path
import sys
import tomllib
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from grant_inbox import grant, grant_agy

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


class GrantAgyTests(unittest.TestCase):
    def test_adds_rules_and_keeps_settings(self):
        settings = {"model": "m", "permissions": {"allow": ["command(gh pr list)"]}}
        updated = grant_agy(settings, "/srv/rstack/memory")
        self.assertEqual(updated["model"], "m")
        self.assertEqual(updated["permissions"]["allow"][0], "command(gh pr list)")
        self.assertIn("command(rstack-memory note)", updated["permissions"]["allow"])
        self.assertIn("command(rstack-memory report)", updated["permissions"]["allow"])
        self.assertIn("read_file(/srv/rstack/memory)", updated["permissions"]["allow"])

    def test_second_grant_is_noop(self):
        settings = grant_agy({}, "/srv/rstack/memory")
        self.assertIsNone(grant_agy(settings, "/srv/rstack/memory"))


if __name__ == "__main__":
    unittest.main()
