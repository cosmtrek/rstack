"""bot-retro 脚本共用的只读数据层：从 T3 Code 的 bots.sqlite 和 statev2.sqlite 还原「用户原话 → bot 派活 → 子线程」链路。

脚本用 `python3 -I` 运行，同目录模块不在 sys.path 里，调用方按文件路径加载本模块。
两个库都以 `mode=ro` 打开，不写任何东西。表结构随 T3 Code 版本变化，读不到的列按缺失处理，不报错退出。

数据位置：
- T3 用户数据目录：$T3_USERDATA，否则 ${T3CODE_HOME:-~/.t3}/userdata；私有配置的 t3_userdata 优先。
- bots.sqlite：<userdata>/bots/bots.sqlite（bot、聊天、子线程、事项、角色审批）
- statev2.sqlite：<userdata>/statev2.sqlite（子线程消息、bot 自己的工作线程里执行过的命令）

链路怎么拼：
- 子线程里 createdBy=system / creationSource=server 的用户消息，是 bot 用 `t3bot thread start/send` 发的派活和追加；
  createdBy=agent / creationSource=mcp 的是别的线程用 t3_thread_send 发来的；createdBy=user 的是用户绕过 bot 直接说的。
- 每条派活消息按时间对上 bot 工作线程里那条 `t3bot ... thread start|send` 命令，命令的 runId 就是 bot 聊天里那一回合的
  turn_run_id，同一回合里、命令发出之前用户发给 bot 的消息就是这条派活的「原话」。
- 回合里没有用户消息时（用户先聊、bot 隔一回合才派活），回退到命令发出前 INFER_WINDOW 秒内、上一条派活命令之后的最近几条用户消息，
  标 inferred；这一回合是 routine 触发的就不回退。对不上命令或回退也找不到的，记为 routine/self。
"""
import datetime as dt
import json
import os
import re
import sqlite3

T3BOT_CMD = re.compile(r'\bthread\s+(start|send)\b')  # 命令里还要出现 t3bot：bot 常先把 CLI 存进变量，下一行再调用
STARTED = re.compile(r'Thread\s+(\S+)\s+started')
INFER_WINDOW = 7200   # 跨回合找原话：命令前 2 小时内
INFER_MAX = 3         # 最多取最近 3 条
REQUIRED = {
    'bots.sqlite': ('bots', 'chat', 'threads'),
    'statev2.sqlite': ('orchestration_v2_projection_messages', 'orchestration_v2_projection_turn_items',
                       'orchestration_v2_projection_threads'),
}


class DataError(Exception):
    """库打不开、不是 SQLite、缺表：调用方转成一句友好报错。"""


def load_config(path, configured):
    """读 JSON 配置。configured=True（来自环境变量）时文件必须存在；格式错一律报 DataError。"""
    path = os.path.expanduser(path)
    if not os.path.exists(path):
        if configured:
            raise DataError(f'BOT_RETRO_CONFIG 指定的配置文件不存在：{path}')
        return {}
    try:
        with open(path, encoding='utf-8') as f:
            cfg = json.load(f)
    except (OSError, UnicodeError, ValueError) as e:
        raise DataError(f'读取配置失败：{path}：{e}')
    if not isinstance(cfg, dict):
        raise DataError(f'配置应为 JSON 对象：{path}')
    return cfg


def userdata_dir(cfg=None):
    cfg = cfg or {}
    p = cfg.get('t3_userdata') or os.environ.get('T3_USERDATA')
    if not p:
        p = os.path.join(os.environ.get('T3CODE_HOME') or '~/.t3', 'userdata')
    return os.path.expanduser(p)


def connect(path):
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    c = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=10)
    c.row_factory = sqlite3.Row
    name = os.path.basename(path)
    try:
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
    except sqlite3.Error as e:
        raise DataError(f'{path} 读不了（{e}），确认它是 T3 Code 的 SQLite 库')
    missing = [t for t in REQUIRED.get(name, ()) if t not in have]
    if missing:
        raise DataError(f'{path} 缺表：{", ".join(missing)}。可能是空库或 T3 Code 版本不匹配，先看 bot_data.py 的表结构假设')
    return c


def parse_ts(s):
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(str(s).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def fmt_ts(t):
    return dt.datetime.fromtimestamp(t).astimezone().strftime('%m-%d %H:%M') if t else '?'


def short(tid):
    """线程 id 里第一个 uuid 的前 8 位（如 <前缀>_1234abcd-... → 1234abcd）；没有 uuid 就取前 8 个字符。"""
    m = re.search(r'([0-9a-f]{8})-[0-9a-f]{4}', tid or '')
    return m.group(1) if m else (tid or '')[:8]


def jload(s, default=None):
    try:
        return json.loads(s) if s else default
    except (TypeError, ValueError):
        return default


def images(att):
    att = att if isinstance(att, list) else jload(att, []) or []
    return sum(1 for a in att if isinstance(a, dict) and (a.get('type') == 'image' or str(a.get('mimeType', '')).startswith('image/')))


def cols(conn, table):
    try:
        return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
    except sqlite3.Error:
        return set()


class Data:
    """一次性读出窗口内需要的东西。since / until 是 epoch 秒；子线程按创建时间落在窗口内取，
    子线程消息和 bot 命令也按 until 截断，所以给定 --until 重跑得到同样的链路（until 之后的追加留给下一期）。"""

    def __init__(self, userdata, since=None, until=None, bot_filter=None):
        self.userdata = userdata
        self.bots_db = connect(os.path.join(userdata, 'bots', 'bots.sqlite'))
        self.state_db = connect(os.path.join(userdata, 'statev2.sqlite'))
        self.since, self.until = since, until
        self.bots = {}
        try:
            bot_rows = list(self.bots_db.execute('SELECT * FROM bots'))
        except sqlite3.Error as e:
            raise DataError(f'读 bots 表失败：{e}')
        for r in bot_rows:
            r = dict(r)
            if bot_filter and r['id'] not in bot_filter and r['name'] not in bot_filter:
                continue
            self.bots[r['id']] = r
        self._chat = {}
        self._cmds = {}

    def in_window(self, t):
        return t is not None and (self.since is None or t >= self.since) and (self.until is None or t < self.until)

    # ---- bot 侧 ----
    def chat(self, bot_id):
        """bot 聊天全量（按 seq），带 ts 和图片数。"""
        if bot_id not in self._chat:
            rows = []
            has_att = 'attachments' in cols(self.bots_db, 'chat')
            try:
                chat_rows = self.bots_db.execute('SELECT * FROM chat WHERE bot_id=? ORDER BY seq', (bot_id,)).fetchall()
            except sqlite3.Error as e:
                raise DataError(f'读 chat 表失败：{e}')
            for r in chat_rows:
                r = dict(r)
                r['ts'] = parse_ts(r.get('created_at'))
                r['imgs'] = images(r.get('attachments')) if has_att else 0
                rows.append(r)
            self._chat[bot_id] = rows
        return self._chat[bot_id]

    def user_msgs_of_run(self, bot_id, run_id):
        return [m for m in self.chat(bot_id) if m['role'] == 'user' and m.get('turn_run_id') == run_id]

    def is_routine_turn(self, bot_id, run_id, ts):
        """这一回合是 routine 触发的：同回合有 Routine 事件，或命令前 2 分钟内有 Routine 触发事件（老数据的事件不带 run id）。"""
        for m in self.chat(bot_id):
            if m['role'] != 'event' or not str(m.get('text') or '').startswith('Routine'):
                continue
            if m.get('turn_run_id') == run_id or (ts and m['ts'] and 0 <= ts - m['ts'] <= 120):
                return True
        return False

    def infer_source(self, bot_id, cmd):
        """回合里没有用户消息时：命令前 INFER_WINDOW 内、上一条派活命令之后的最近 INFER_MAX 条用户消息。"""
        t = cmd['start']
        if t is None or self.is_routine_turn(bot_id, cmd['run_id'], t):
            return []
        prev = max((c['start'] for c in self.commands(bot_id) if c['start'] is not None and c['start'] < t - 1), default=None)
        lo = max(t - INFER_WINDOW, prev or 0)
        cand = [m for m in self.chat(bot_id) if m['role'] == 'user' and m['ts'] is not None and lo < m['ts'] <= t]
        return cand[-INFER_MAX:]

    def threads(self, bot_id):
        """bot 派出的子线程（bots.threads），按创建时间。"""
        out = []
        try:
            thread_rows = self.bots_db.execute('SELECT * FROM threads WHERE bot_id=? ORDER BY created_at', (bot_id,)).fetchall()
        except sqlite3.Error as e:
            raise DataError(f'读 threads 表失败：{e}')
        for r in thread_rows:
            r = dict(r)
            r['ts'] = parse_ts(r.get('created_at'))
            out.append(r)
        return out

    def role_text(self, bot_id):
        p = os.path.join(self.userdata, 'bots', bot_id, 'role.md')
        try:
            with open(p, encoding='utf-8') as f:
                return f.read()
        except OSError:
            return None

    def role_changes(self, bot_id):
        """发起过的 role 变更（questions 里 argv 以 role 开头的），带审批状态 open / approved / declined / expired。"""
        out = []
        try:
            q = self.bots_db.execute('SELECT * FROM questions WHERE bot_id=? ORDER BY created_at', (bot_id,))
        except sqlite3.Error:
            return out
        for r in q:
            a = jload(r['action'], {}) or {}
            argv = a.get('argv') or []
            if argv[:1] == ['role']:
                out.append({'ts': parse_ts(r['created_at']), 'status': r['status'], 'argv': argv[:2], 'text': r['text']})
        return out

    def _rows(self, q, args):
        try:
            return self.state_db.execute(q, args).fetchall()
        except sqlite3.Error as e:
            raise DataError(f'读 statev2.sqlite 失败（{e}），可能是 T3 Code 版本不匹配')

    # ---- bot 工作线程里的 t3bot 命令 ----
    def commands(self, bot_id):
        """bot 工作线程里含 `t3bot ... thread start|send` 的命令：input / output / exitCode / runId / 起止时间。"""
        if bot_id in self._cmds:
            return self._cmds[bot_id]
        wt = self.bots[bot_id].get('work_thread_id')
        out = []
        if wt:
            q = ("SELECT run_id, payload_json FROM orchestration_v2_projection_turn_items "
                 "WHERE thread_id=? AND type='command_execution' ORDER BY ordinal")
            for run_id, p in self._rows(q, (wt,)):
                d = jload(p, {}) or {}
                inp = d.get('input') or ''
                if not isinstance(inp, str) or 't3bot' not in inp or not T3BOT_CMD.search(inp):
                    continue
                outp = d.get('output') if isinstance(d.get('output'), str) else ''
                out.append({
                    'run_id': d.get('runId') or run_id, 'input': inp, 'output': outp,
                    'exit': d.get('exitCode'), 'start': parse_ts(d.get('startedAt')), 'end': parse_ts(d.get('completedAt')),
                    'started_threads': STARTED.findall(outp),
                })
        self._cmds[bot_id] = out
        return out

    def match_command(self, bot_id, thread_id, ts, kind):
        """派活消息 → 发出它的那条命令：start 看输出里的线程 id，send 看输入里的线程 id；时间取最近的。"""
        best, gap = None, None
        for c in self.commands(bot_id):
            hit = thread_id in c['started_threads'] if kind == 'dispatch' else (thread_id in c['input'] and ' send' in c['input'])
            if not hit or c['start'] is None or ts is None:
                continue
            g = abs(ts - c['start'])
            if g <= 900 and (gap is None or g < gap):
                best, gap = c, g
        return best

    # ---- 子线程侧 ----
    def thread_messages(self, thread_id):
        """子线程消息（非流式），带分类：dispatch / followup / peer / user_direct / notice / assistant。"""
        rows = []
        q = ('SELECT role, created_at, payload_json FROM orchestration_v2_projection_messages '
             'WHERE thread_id=? AND streaming=0 ORDER BY created_at, message_id')
        first_bot = True
        for role, created, p in self._rows(q, (thread_id,)):
            d = jload(p, {}) or {}
            text = d.get('text') if isinstance(d.get('text'), str) else ''
            by, src = d.get('createdBy'), d.get('creationSource')
            if role == 'assistant':
                kind = 'assistant'
            elif d.get('notification') or d.get('delegatedCompletion'):
                kind = 'notice'
            elif by == 'system' and src == 'server':
                kind = 'dispatch' if first_bot else 'followup'
                first_bot = False
            elif by == 'user':
                kind = 'user_direct'
            elif by == 'agent':
                kind = 'peer'
            else:
                kind = 'other'
            rows.append({'role': role, 'kind': kind, 'ts': parse_ts(created), 'text': text,
                         'imgs': images(d.get('attachments')), 'sender': d.get('senderThreadId')})
        return rows

    def thread_meta(self, thread_id):
        r = next(iter(self._rows('SELECT title, payload_json FROM orchestration_v2_projection_threads WHERE thread_id=?',
                                 (thread_id,))), None)
        if not r:
            return {'title': '', 'model': None, 'provider': None}
        d = jload(r['payload_json'], {}) or {}
        ms = d.get('modelSelection') or {}
        return {'title': r['title'], 'model': ms.get('model'), 'provider': ms.get('instanceId') or d.get('providerInstanceId')}

    def runs(self, thread_id):
        """子线程的运行记录：(ordinal, status)。"""
        try:
            return [(o, s) for o, s in self.state_db.execute(
                'SELECT ordinal, status FROM orchestration_v2_projection_runs WHERE thread_id=? ORDER BY ordinal', (thread_id,))]
        except sqlite3.Error:
            return []

    def chain(self, bot_id, thread_row):
        """一个子线程的完整链路：元信息、每条发给它的消息及其原话、子线程回复。"""
        tid = thread_row['thread_id']
        msgs = self.thread_messages(tid)
        if self.until is not None:
            msgs = [m for m in msgs if m['ts'] is None or m['ts'] < self.until]
        for m in msgs:
            if m['kind'] in ('dispatch', 'followup'):
                cmd = self.match_command(bot_id, tid, m['ts'], m['kind'])
                m['cmd'] = cmd
                m['source'], m['inferred'] = [], False
                if not cmd:
                    continue
                # 同一回合里命令发出之后才到的用户消息不算这条派活的原话
                m['source'] = [s for s in self.user_msgs_of_run(bot_id, cmd['run_id'])
                               if s['ts'] is None or cmd['start'] is None or s['ts'] <= cmd['start'] + 5]
                if not m['source']:
                    m['source'] = self.infer_source(bot_id, cmd)
                    m['inferred'] = bool(m['source'])
        return {'bot_id': bot_id, 'thread': thread_row, 'meta': self.thread_meta(tid), 'messages': msgs, 'runs': self.runs(tid)}
