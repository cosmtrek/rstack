from pathlib import Path
import sys
import tomllib
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from grant_inbox import grant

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


if __name__ == "__main__":
    unittest.main()
