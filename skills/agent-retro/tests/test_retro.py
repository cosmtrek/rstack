"""Exercise retro against isolated, synthetic host transcripts."""

import argparse
from contextlib import closing, redirect_stdout
import datetime as dt
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
SINCE = '2025-01-02T00:00:00+00:00'
UNTIL = '2025-01-04T00:00:00+00:00'
STAMP = '2025-01-03T12:00:00+00:00'


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RetroTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = {
            'HOME': str(self.root / 'home'),
            'PATH': os.defpath,
            'TZ': 'UTC',
            'T3_USERDATA': str(self.root / 't3' / 'userdata'),
            **{key: str(self.root / key.lower()) for key in (
                'RSTACK_HOME', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'GEMINI_HOME',
                'AGENT_RETRO_DIR',
            )},
        }
        self.cwd = self.root / 'project'
        self.cwd.mkdir()
        self.bot = str(Path(self.env['T3_USERDATA']) / 'bots' / 'example')
        self.out = Path(self.env['AGENT_RETRO_DIR']) / 'report'
        self.scan_args = ['--since', SINCE, '--until', UNTIL, '--out', str(self.out)]

    def jsonl(self, path, records):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(row) + '\n' for row in records), encoding='utf-8')
        mtime = dt.datetime.fromisoformat(STAMP).timestamp()
        os.utime(path, (mtime, mtime))
        return path

    def codex(self, sid, *, archived=False, cutoff=None, **meta):
        folder = 'archived_sessions' if archived else 'sessions/2025/01/03'
        records = [{'type': 'session_meta', 'timestamp': STAMP, 'payload': {
            'id': sid, 'cwd': str(self.cwd), 'source': 'cli', **meta,
        }}]
        if cutoff:
            records.append({'type': 'response_item', 'timestamp': cutoff, 'payload': {
                'type': 'function_call', 'name': 'exec_command',
                'arguments': json.dumps({'cmd': 'python3 agent-retro/scripts/scan.py --since yesterday'}),
            }})
        records.extend([
            {'type': 'response_item', 'timestamp': STAMP, 'payload': {
                'type': 'message', 'role': 'user', 'content': f'Codex fixture {sid}',
            }},
            {'type': 'response_item', 'timestamp': STAMP, 'payload': {
                'type': 'function_call', 'name': 'exec_command', 'arguments': '{"cmd": "ls"}',
            }},
        ])
        path = Path(self.env['CODEX_HOME']) / folder / f'rollout-2025-01-03-{sid}.jsonl'
        return self.jsonl(path, records)

    def claude(self, sid, *, cutoff=None, **meta):
        common = {'sessionId': sid, 'cwd': str(self.cwd), 'timestamp': STAMP, **meta}
        records = []
        if cutoff:
            records.append({**common, 'timestamp': cutoff, 'type': 'user', 'message': {
                'content': '<command-name>/agent-retro</command-name>',
            }})
        records.extend([
            {**common, 'type': 'user', 'message': {'content': f'Claude fixture {sid}'}},
            {**common, 'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'name': 'Bash', 'id': sid, 'input': {'command': 'ls'}},
            ]}},
        ])
        path = Path(self.env['CLAUDE_CONFIG_DIR']) / 'projects' / 'project' / f'{sid}.jsonl'
        return self.jsonl(path, records)

    def agy(self, brain, sid, *, depth=0, cwd=None, cutoff=None):
        records = []
        if cutoff:
            records.append({'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
                            'created_at': cutoff, 'content': '/agent-retro'})
        records.extend([
            {'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'created_at': STAMP,
             'content': f'Antigravity fixture {sid}'},
            {'type': 'PLANNER_RESPONSE', 'created_at': STAMP, 'tool_calls': [
                {'name': 'run_command', 'args': {'CommandLine': 'ls'}},
            ]},
        ])
        path = self.jsonl(brain / sid / '.system_generated/logs/transcript_full.jsonl', records)
        with closing(sqlite3.connect(brain.parent / 'conversation_summaries.db')) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS conversation_summaries '
                       '(conversation_id TEXT, workspace_uris TEXT, nesting_depth INTEGER)')
            db.execute('INSERT INTO conversation_summaries VALUES (?, ?, ?)',
                       (sid, json.dumps([Path(cwd or self.cwd).as_uri()]), depth))
        return path

    def command(self, script, *args):
        result = subprocess.run(
            [sys.executable, '-IB', str(SCRIPTS / f'{script}.py'), *args],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def reports(self):
        metrics = json.loads((self.out / 'metrics.json').read_text(encoding='utf-8'))
        turns = (self.out / 'turns.tsv').read_text(encoding='utf-8')
        return metrics, turns

    def test_archived_codex_session_is_scanned_and_inspectable(self):
        sid = 'archived0001'
        self.codex(sid, archived=True)
        self.command('scan', *self.scan_args)
        metrics, turns = self.reports()
        self.assertEqual(metrics['sessions']['codex'], 1)
        self.assertEqual(metrics['tool_calls'], 1)
        self.assertIn(f'cx:{sid}', turns)
        turn = self.command('turn', f'cx:{sid}|01-03 12:00|Codex fixture')
        self.assertIn(f'Codex fixture {sid}', turn)

    def test_scan_excludes_automated_sessions_and_sidechain_records(self):
        self.codex('interactive1')
        self.codex('exec00000001', source='exec')
        self.codex('parent000001', parent_thread_id='parent')
        self.codex('subagent0001', source={'subagent': {'other': 'review'}})
        self.codex('codexbot0001', cwd=self.bot)
        self.codex('delegated001')
        self.claude('sdk-cli', entrypoint='sdk-cli')
        self.claude('sidechain', isSidechain=True)
        self.claude('claude-bot', cwd=self.bot)
        self.claude('delegated-claude')
        mixed = self.claude('mixed-session')
        with mixed.open('a', encoding='utf-8') as f:
            f.write(json.dumps({'type': 'user', 'isSidechain': True, 'timestamp': STAMP,
                                'cwd': self.bot, 'message': {'content': 'Sidechain in main transcript'}}) + '\n')
            f.write(json.dumps({'type': 'user', 'isSidechain': True, 'timestamp': SINCE,
                                'message': {'content': '<command-name>/agent-retro</command-name>'}}) + '\n')

        brain = Path(self.env['GEMINI_HOME']) / 'antigravity' / 'brain'
        self.agy(brain, 'headless-review', depth=0)
        self.agy(brain, 'antigravity-bot', cwd=self.bot)
        for host, sid in [('agy', 'headless-review'), ('claude', 'delegated-claude'), ('codex', 'delegated001')]:
            run = Path(self.env['RSTACK_HOME']) / 'state/delegate/runs' / f'synthetic-{host}'
            run.mkdir(parents=True)
            (run / 'meta').write_text(f'backend={host}\nthread={sid}\n', encoding='utf-8')

        self.command('scan', *self.scan_args)
        metrics, turns = self.reports()
        self.assertEqual(metrics['sessions'], {'claude': 1, 'codex': 1, 'agy': 0})
        self.assertEqual(metrics['tool_calls'], 2)
        self.assertEqual(metrics['user_turns'], 2)
        self.assertEqual({row.split('\t')[2] for row in turns.splitlines()},
                         {'cl:mixed-se', 'cx:interactive1'})

    def test_t3_provider_discovers_unknown_depth_and_excludes_subagent(self):
        brain = Path(self.env['T3_USERDATA']) / 'providers/antigravity/p1/antigravity-acp/brain'
        self.agy(brain, 'null-depth', depth=None)
        self.agy(brain, 'child-session', depth=1)

        self.command('scan', *self.scan_args)
        metrics, turns = self.reports()
        self.assertEqual(metrics['sessions']['agy'], 1)
        self.assertEqual(metrics['excluded_agy_subagents'], 1)
        self.assertEqual(metrics['tool_calls'], 1)
        self.assertIn('ag:null-dep', turns)
        self.assertNotIn('child-session', turns)
        turn = self.command('turn', 'ag:null-dep|01-03 12:00|Antigravity fixture')
        self.assertIn('Antigravity fixture null-depth', turn)

    def test_fully_excluded_retro_cuts_are_forwarded_to_timing(self):
        scan = load_script('scan')
        brain = Path(self.env['GEMINI_HOME']) / 'antigravity' / 'brain'
        earlier = '2025-01-01T23:59:00+00:00'
        expected = {
            str(self.codex('retro0000001', archived=True, cutoff=SINCE)): dt.datetime.fromisoformat(SINCE).timestamp(),
            str(self.claude('retro-claude', cutoff=earlier)): dt.datetime.fromisoformat(earlier).timestamp(),
            str(self.agy(brain, 'retro-agy', cutoff=SINCE)): dt.datetime.fromisoformat(SINCE).timestamp(),
        }
        with patch.dict(os.environ, self.env, clear=True):
            timing = scan._load('lead_timing', ('..', '..', 'agent-lead', 'scripts', 'timing.py'))
            load = scan._load

            def load_with_spy(name, rel):
                return timing if name == 'lead_timing' else load(name, rel)

            with patch.object(timing, 'analyze', autospec=True, side_effect=timing.analyze) as analyze, \
                 patch.object(scan, '_load', side_effect=load_with_spy), \
                 patch.object(sys, 'argv', ['scan.py', *self.scan_args]), redirect_stdout(io.StringIO()):
                previous_umask = os.umask(0o077)
                try:
                    scan.main()
                finally:
                    os.umask(previous_umask)
                analyze.assert_called_once()
                self.assertEqual(analyze.call_args.kwargs['retro_cuts'], expected)
            window = tuple(dt.datetime.fromisoformat(stamp).timestamp() for stamp in (SINCE, UNTIL))
            self.assertEqual(len(list(timing.iter_main_sessions(*window))), 3)
            self.assertEqual(list(timing.iter_main_sessions(*window, retro_cuts=expected)), [])
        metrics, turns = self.reports()
        self.assertEqual(metrics['sessions'], {'claude': 0, 'codex': 0, 'agy': 0})
        self.assertEqual(metrics['tool_calls'], 0)
        self.assertEqual(len(metrics['excluded_retro_sessions']), 3)
        self.assertEqual(turns, '')

    def test_legacy_shims_forward_helpers_and_preserve_summary_shape(self):
        path_shim, agy = load_script('rstack_paths'), load_script('agy_log')
        from lib.rstack_shared import paths, sessions

        brain = Path(self.env['GEMINI_HOME']) / 'antigravity' / 'brain'
        transcript = self.agy(brain, 'unknown-depth', depth=None)
        with patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(path_shim.RSTACK_HOME, str(paths.rstack_home()))
            self.assertEqual(path_shim.CONFIG_DIR, str(paths.config_dir()))
            self.assertEqual(path_shim.STATE_DIR, str(paths.state_dir()))
            self.assertEqual(path_shim.AGENT_RETRO_DIR, str(paths.retro_dir()))
            self.assertEqual(agy.brain_dirs(), [str(brain)])
        self.assertIs(path_shim.git_root, paths.git_root)
        self.assertIs(path_shim.is_rstack_repo, paths.is_rstack_repo)
        self.assertIs(path_shim.refuse_repo_out, paths.refuse_repo_out)
        for name in ('config_dirs', 'conversations', 'user_text', 'steps', 'command', 'file_path', 'result_error'):
            with self.subTest(helper=name):
                self.assertIs(getattr(agy, name), getattr(sessions, f'agy_{name}'))
        self.assertEqual(agy.summaries(brain), {
            'unknown-depth': {'workspaces': [str(self.cwd)], 'depth': 0},
        })
        self.assertIsNone(sessions.agy_summaries(brain)['unknown-depth'].depth)
        self.assertEqual(agy.ts({'created_at': STAMP}), next(agy.steps(transcript))[1])

    def test_replay_resolves_questions_from_current_retro_dir(self):
        replay = load_script('replay')
        question = {'id': 'synthetic', 'prompt': 'Inspect the fixture.'}
        replay_file = Path(self.env['AGENT_RETRO_DIR']) / 'replays' / 'synthetic.json'
        replay_file.parent.mkdir(parents=True)
        replay_file.write_text(json.dumps(question), encoding='utf-8')
        with patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(replay.load_questions(argparse.ArgumentParser()), [question])


if __name__ == '__main__':
    unittest.main()
