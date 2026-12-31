"""Exercise retro against isolated, synthetic host transcripts."""

import argparse
from contextlib import closing, redirect_stderr, redirect_stdout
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

    def test_scan_v14_keeps_short_messages_and_only_objective_rates(self):
        short = 'x' * 300
        long = 'y' * 301
        messages = ['不对，检查原文件', '进度怎么样', '好的', short, long]
        with self.codex('shortturn001').open('a', encoding='utf-8') as transcript:
            for message in messages:
                transcript.write(json.dumps({'type': 'response_item', 'timestamp': STAMP, 'payload': {
                    'type': 'message', 'role': 'user', 'content': message,
                }}) + '\n')

        self.command('scan', *self.scan_args)
        metrics, turns = self.reports()
        self.assertEqual(load_script('scan').METRICS_VERSION, 14)
        self.assertEqual(metrics['metrics_version'], 14)
        self.assertEqual(set(metrics['rates']), {
            'help_lookup_per_1k_tools', 'denied_per_1k_tools', 'tool_error_per_1k_tools',
        })
        self.assertTrue({'self_correction', 'intervention_correction',
                         'intervention_observability', 'empty_confirm'}.isdisjoint(metrics))
        tags = {message: tag for *_, tag, message in (row.split('\t') for row in turns.splitlines())}
        self.assertEqual(tags['不对，检查原文件'], '纠正?')
        self.assertEqual(tags['进度怎么样'], '追问?')
        self.assertEqual(tags['好的'], '空确认')
        self.assertEqual(tags[short], '')
        self.assertNotIn(long, tags)
        samples = (self.out / 'samples.md').read_text(encoding='utf-8')
        self.assertNotIn('```json', samples)
        self.assertNotIn('"metrics_version"', samples)
        self.assertIn('指标 v14', samples)

    def test_scan_entities_and_cheatsheet_require_configuration(self):
        for index in range(3):
            with self.claude(f'flow-{index}').open('a', encoding='utf-8') as transcript:
                transcript.write(json.dumps({
                    'type': 'assistant', 'cwd': str(self.cwd), 'timestamp': STAMP,
                    'message': {'content': [
                        {'type': 'tool_use', 'name': 'Bash', 'input': {
                            'command': 'cat > run.sh <<EOF\n# Authorization: example\nEOF\ngh run --help --task-id demo1234',
                        }},
                        {'type': 'tool_use', 'name': 'Skill', 'input': {'skill': 'cli-cheatsheet'}},
                    ]},
                }) + '\n')
        config = self.root / 'scan-settings.json'
        self.env['AGENT_RETRO_CONFIG'] = str(config)
        for cfg in ({}, {'entity_regex': '', 'cheatsheet_skill': ''},
                    {'entity_regex': r'(--task-id \S+)', 'cheatsheet_skill': 'cli-cheatsheet'}):
            with self.subTest(cfg=cfg):
                config.write_text(json.dumps(cfg), encoding='utf-8')
                self.command('scan', *self.scan_args)
                metrics, _ = self.reports()
                self.assertEqual(metrics['flows']['adhoc_wrappers'], {'scripts': 3, 'sessions': 3})
                self.assertEqual(metrics['help']['sessions'], 3)
                if cfg.get('entity_regex'):
                    self.assertEqual(metrics['flows']['repeated_entities'][0][:3],
                                     ['--task-id demo1234', 3, 3])
                    self.assertEqual(metrics['help']['sessions_loaded_cheatsheet'], 3)
                else:
                    self.assertNotIn('repeated_entities', metrics['flows'])
                    self.assertNotIn('sessions_loaded_cheatsheet', metrics['help'])

    def test_skill_stats_keeps_objective_sentinels_and_reads_v7_through_v13(self):
        skill_stats = load_script('skill_stats')
        since = dt.datetime.fromisoformat(SINCE).timestamp()
        until = dt.datetime.fromisoformat(UNTIL).timestamp()
        prior = self.jsonl(self.root / 'prior.jsonl', [
            {'metrics_version': version, 'since': '2024-11-01T00:00:00+00:00', 'until': SINCE,
             **({'skill_usage': {'recent': 1}} if version == 7 else
                {'skills': {'used_last': {'recent': '2025-01-02'}, 'co_used': []}})}
            for version in range(7, 14)
        ])
        history = skill_stats.history(prior, since)
        self.assertEqual([row['used'] for row in history], [['recent']] * 7)
        inventory = {}
        for name in ('idle', 'bundle:unused', 'long', 'explicit', 'recent'):
            inventory[name] = {
                'scope': 'plugin' if ':' in name else 'personal', 'plugin': 'bundle' if ':' in name else None,
                'hosts': {'codex'}, 'repos': set(), 'mtime': 0, 'lines': 10,
                'description': 'd' * 400 if name == 'long' else '', 'path': str(self.root / name),
            }
        stats = skill_stats.SkillStats({})
        for index in range(5):
            session = f'cx:{index}'
            stats.user(session, '/explicit' if index < 4 else 'Ordinary request')
            stats.use('explicit', session, since, 'load')
            if index < 2:
                stats.use('long', session, since, 'load')
        with patch.object(skill_stats, 'inventory', return_value=(inventory, set())):
            report = stats.report({}, [], since, until, history)
        self.assertTrue({'similar_descriptions', 'co_used'}.isdisjoint(report))
        for row in report['by_skill'].values():
            self.assertNotIn('corrected_after_auto', row)
        self.assertEqual(report['by_skill']['explicit']['explicit'], 4)
        self.assertEqual(report['by_skill']['explicit']['auto'], 1)
        self.assertEqual(report['by_skill']['explicit']['by_host'], {'cx': 5})
        self.assertEqual({(row['skill'], row['action']) for row in report['candidates']}, {
            ('idle', '清除'), ('bundle', '停用插件'), ('long', '缩短描述'), ('explicit', '改描述'),
        })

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
        question = {'id': 'synthetic', 'prompt': 'Inspect the fixture.', 'expected': 'Fixture is present.'}
        replay_file = Path(self.env['AGENT_RETRO_DIR']) / 'replays' / 'synthetic.json'
        replay_file.parent.mkdir(parents=True)
        replay_file.write_text(json.dumps(question), encoding='utf-8')
        with patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(replay.load_questions(argparse.ArgumentParser()), [question])

    def test_replay_rejects_vacuous_assertions(self):
        replay = load_script('replay')
        replay_file = Path(self.env['AGENT_RETRO_DIR']) / 'replays' / 'vacuous.json'
        replay_file.parent.mkdir(parents=True)
        for fields in ({}, {'expected': '  ', 'must_contain': [], 'must_not_contain': []},
                       {'must_contain': ['']}, {'must_not_contain': [' ']}):
            with self.subTest(fields=fields), patch.dict(os.environ, self.env, clear=True):
                replay_file.write_text(json.dumps({'id': 'vacuous', 'prompt': 'Inspect.', **fields}), encoding='utf-8')
                with redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as error:
                    replay.load_questions(argparse.ArgumentParser())
                self.assertEqual(error.exception.code, 2)
                self.assertIn('vacuous.json', stderr.getvalue())
                self.assertRegex(stderr.getvalue(), '有效断言|非空正则')

    def test_replay_only_updates_selected_rows_and_status_uses_current_run(self):
        replay = load_script('replay')
        case_dir = Path(self.env['AGENT_RETRO_DIR']) / 'replays'
        case_dir.mkdir(parents=True)
        for case_id in ('first', 'second', 'third'):
            (case_dir / f'{case_id}.json').write_text(json.dumps({
                'id': case_id, 'prompt': 'Inspect.', 'must_not_contain': ['regression'],
            }), encoding='utf-8')
        summary = self.out / 'replays' / 'summary.json'
        summary.parent.mkdir(parents=True)
        stale = {'id': 'second', 'pass': None, 'reason': 'old result'}
        unrelated = {'id': 'first', 'pass': False, 'judge': 'keep this result'}
        summary.write_text(json.dumps([unrelated, stale]), encoding='utf-8')

        def run_case(q, *_):
            return {'id': q['id'], 'pass': True}

        previous_umask = os.umask(0o077)
        try:
            with (
                patch.dict(os.environ, self.env, clear=True),
                patch.object(sys, 'argv', ['replay.py', '--out', str(self.out), '--only', 'second,third']),
                patch.object(replay.shutil, 'which', return_value='codex'),
                patch.object(replay, 'run', side_effect=run_case) as run,
                redirect_stdout(io.StringIO()) as stdout,
            ):
                self.assertEqual(replay.main(), 0)
                self.assertEqual([call.args[0]['id'] for call in run.call_args_list], ['second', 'third'])
                self.assertIn('通过 2/2', stdout.getvalue())
        finally:
            os.umask(previous_umask)
        self.assertEqual(json.loads(summary.read_text(encoding='utf-8')),
                         [unrelated, {'id': 'second', 'pass': True}, {'id': 'third', 'pass': True}])


if __name__ == '__main__':
    unittest.main()
