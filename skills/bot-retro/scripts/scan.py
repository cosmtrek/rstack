#!/usr/bin/env python3
"""只读扫描一段时间内 T3 Code bot 的派活链路，产出复盘用的指标和样本。

用法: python3 -I scan.py --since 2026-11-30 [--until 2026-12-07] [--bot <名字或 id>]... [--out <目录>]
产物（默认写 $BOT_RETRO_DIR/<年>-W<周>/，BOT_RETRO_DIR 默认 $RSTACK_HOME/bot-retro）:
  metrics.json  固定指标（按 bot 分组 + 合计），跨期比 rates（每 10 次派活、每 100 条用户消息）
  chains.tsv    每个子线程一行：原话长度、派活长度、膨胀比、语言、新增的设计取值、图片转发、追加次数、各类异常标记
  samples.md    每类异常的样本（截短），归因从这里挑
  turns.tsv     窗口内用户发给 bot 的所有消息（时间 / bot / 标签 / 原文），介入判读以它为准

链路的拼法见 bot_data.py。指标口径改动要同步改 METRICS_VERSION 并写进台账，否则跨期对比失真。
环境相关的配置（数据目录、补充正则、复盘线程的识别）放 $BOT_RETRO_CONFIG，默认 $RSTACK_HOME/config/bot-retro.json，
格式见 config.example.json；没有配置文件时用下面的通用默认值。
"""
import argparse
import collections
import datetime as dt
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.realpath(__file__))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bd = _load('bot_data', os.path.join(HERE, 'bot_data.py'))
paths = _load('rstack_paths', os.path.join(HERE, '..', '..', 'agent-retro', 'scripts', 'rstack_paths.py'))

METRICS_VERSION = 1
BOT_RETRO_DIR = os.path.expanduser(os.environ.get('BOT_RETRO_DIR') or os.path.join(paths.RSTACK_HOME, 'bot-retro'))


def load_config():
    configured = os.environ.get('BOT_RETRO_CONFIG')
    try:
        return bd.load_config(configured or os.path.join(paths.CONFIG_DIR, 'bot-retro.json'), bool(configured))
    except bd.DataError as e:
        sys.exit(str(e))


CFG = load_config()


def extend(builtin, key, flags=0):
    """内置正则 + 配置里补充的（字符串或列表，按「或」合并）。"""
    extra = CFG.get(key) or []
    extra = [extra] if isinstance(extra, str) else extra
    try:
        if not isinstance(extra, list) or not all(isinstance(x, str) for x in extra):
            raise TypeError('应为正则字符串或字符串列表')
        for x in extra:
            re.compile(x)
    except (TypeError, re.error) as e:
        sys.exit(f'配置 {key} 无效：{e}')
    return re.compile('|'.join([f'(?:{builtin})'] + [f'(?:{x})' for x in extra]), flags)


# ---- 用户发给 bot 的消息：预标注，只做参考，以人工通读 turns.tsv 为准 ----
USER_CORR = extend(r'不对|不是这样|错了|搞错|没理解|不是我要的|推翻|撤回|回滚|改回|不要加|没必要|不喜欢|太大了|有点大|有点怪|没对齐|不对齐'
                   r'|还有些问题|还有问题|没看到|是真实|为什么不是|为啥不是|我说的是|我的意思是', 'user_corr')
USER_OBS = extend(r'为啥这么慢|为什么这么慢|怎么这么慢|为啥没回|没回我|怎么没反应|卡住了|进展怎么样|进度怎么样|现在什么情况|跑到哪了|还在跑', 'user_obs')
# ---- 派活消息 ----
FLAG_LEAK = re.compile(r'^\s*--(?:prompt|message|text|title|context|project|item|follow)\b')
# 被 shell 吞掉的内联代码：空的 ``、标识符位置上的空括号、「词 + 两个空格 + 标点」
SWALLOWED = re.compile(r'(?<!`)``(?!`)|(?<![\w.\])])\(\s*\)(?!\s*=>)|\S {2,}[+,，、)）]')
# 设计取值：Tailwind 风格的类名、像素值、色值。只统计用户原话里没有、bot 自己加的
DESIGN_TOKEN = extend(
    r'(?<![\w-])-?(?:[mp][xytrbl]?|gap(?:-[xy])?|space-[xy]|rounded(?:-[a-z]{1,2})?|bg|text|border(?:-[xytrbl])?|ring|shadow'
    r'|[wh]|min-[wh]|max-[wh]|size|leading|tracking|font|opacity|z|inset|top|left|right|bottom|translate-[xy])-[\w./\[\]%#-]+'
    r'|(?<![\w-])\d+(?:\.\d+)?px\b|#[0-9a-fA-F]{3,8}\b', 'design_token')
# 「已 / has」必选：「待用户确认」「请用户批准」是在等确认，不是转达批准
APPROVAL = re.compile(r'(?:用户|user)\s*(?:已经?|has|have)\s*(?:批准|确认|同意|拍板|approved|confirmed|signed off)', re.I)
QUOTE = re.compile(r'^\s*>|「[^」]{4,}」|“[^”]{4,}”|原话|verbatim|quote', re.M | re.I)
# ---- 子线程回复 ----
# 拒绝执行：要同时出现「确认不了」和「批准 / 用户本人」，只提到「另一个线程」不算
REFUSAL = extend(r'(?:无法|没法|不能)确认.{0,30}(?:批准|同意|是你|你本人|用户)|不是你本人发的|prompt injection'
                 r'|(?:can(?:no|\')t|unable to|not able to) (?:verify|confirm).{0,60}(?:approv|the user|you(?:rself)?\b)', 'refusal', re.I)
# 交付时自承没在目标环境看过效果（真机、模拟器、截图）。「没重跑测试」不算
UNVERIFIED = extend(r'(?:没|未)(?:有)?在.{0,8}(?:真机|模拟器|手机上|移动端)|还没.{0,8}(?:真机|模拟器|截图|看过效果)|(?:无法|没法|没能)截图'
                    r"|not (?:yet )?(?:verified|tested|checked) on (?:a |the )?(?:device|simulator|phone|mobile)"
                    r'|could(?:n\'t| not) (?:take|capture) (?:a )?screenshot|without (?:a )?(?:device|simulator) (?:check|run)', 'unverified', re.I)
# 复盘线程本身（分析 bot 会话的）不计，避免引用的旧案例被算成本期异常
RETRO_THREAD = extend(r'bot-retro|agent-retro|weekly-retro|(?:分析|复盘).{0,12}bot.{0,8}(?:历史)?(?:会话|聊天)', 'retro_thread', re.I)
CJK = re.compile(r'[㐀-鿿]')


def cjk_ratio(s):
    letters = [ch for ch in s if ch.isalpha()]
    return sum(1 for ch in letters if CJK.match(ch)) / len(letters) if letters else 0.0


def shell_risk(cmd):
    """t3bot thread start/send 之后的参数里会被 shell 展开的字符：双引号里或未加引号的反引号、双引号里的 $(。
    之前的 T3BOT=$(...) 之类是 bot 自己写的命令替换，不算；heredoc、单引号里的不算；"$(cat <<'EOF' ...)" 是安全写法，不算。"""
    if re.search(r"<<-?\s*'", cmd):
        cmd = re.sub(r"<<-?\s*'(\w+)'.*?\n\s*\1\b", ' ', cmd, flags=re.S)
    m = bd.T3BOT_CMD.search(cmd)
    if not m:
        return []
    start = m.end()
    state, i, hits = None, 0, set()
    while i < len(cmd):
        ch = cmd[i]
        if state != "'" and ch == '\\':
            i += 2
            continue
        if state is None and ch in '"\'':
            state = ch
        elif state == ch:
            state = None
        elif state != "'" and i >= start:
            if ch == '`':
                hits.add('backtick')
            elif state == '"' and cmd.startswith('$(', i) and not re.match(r'\$\(\s*cat\b', cmd[i:]):
                hits.add('cmd_subst')
        i += 1
    return sorted(hits)


def kept_original(src, msg, min_len=8):
    """原话里 ≥min_len 字的行（或句）有多少逐字出现在派活消息里。"""
    parts = [p.strip() for p in re.split(r'[\n。！？!?]', src) if len(p.strip()) >= min_len]
    if not parts:
        return None
    return sum(1 for p in parts if p in msg) / len(parts)


def window(args):
    def ts(s, end=False):
        d = dt.datetime.fromisoformat(s)
        if len(s) <= 10 and end:
            d += dt.timedelta(days=1)
        return (d if d.tzinfo else d.astimezone()).timestamp()
    since = ts(args.since)
    until = ts(args.until, end=True) if args.until else dt.datetime.now().timestamp()
    return since, until


def analyze_chain(ch):
    msgs = ch['messages']
    bot_msgs = [m for m in msgs if m['kind'] in ('dispatch', 'followup')]
    first = next((m for m in bot_msgs if m['kind'] == 'dispatch'), None)
    asst = [m for m in msgs if m['kind'] == 'assistant']
    src = '\n'.join(s['text'] for s in (first or {}).get('source', []))
    # 同一条用户消息可能是多条派活 / 追加的原话，图片只算一次
    src_seen = {s.get('id') or id(s): s for m in bot_msgs for s in m.get('source', [])}
    src_imgs = sum(s['imgs'] for s in src_seen.values())
    fwd_imgs = sum(m['imgs'] for m in bot_msgs)
    prompt = first['text'] if first else ''
    added = []
    if first and src:
        seen = set(DESIGN_TOKEN.findall(src))
        added = sorted({t for t in DESIGN_TOKEN.findall(prompt) if t not in seen})
    flags = collections.OrderedDict()
    leaks = [m for m in bot_msgs if FLAG_LEAK.match(m['text'])]
    swallowed = [m for m in bot_msgs if SWALLOWED.search(m['text'])]
    risky = [m for m in bot_msgs if m.get('cmd') and shell_risk(m['cmd']['input'])]
    corr_fwd = [m for m in bot_msgs if m['kind'] == 'followup' and any(USER_CORR.search(s['text']) for s in m.get('source', []))]
    # 批准经 t3bot 派活 / 追加，或经 t3_thread_send（peer）转来，都要带用户原话
    approvals = [m for m in msgs if m['kind'] in ('dispatch', 'followup', 'peer') and APPROVAL.search(m['text']) and not QUOTE.search(m['text'])]
    src_cjk, msg_cjk = cjk_ratio(src), cjk_ratio(prompt)
    if not first:
        origin = 'none'
    elif first.get('source'):
        origin = 'user_inferred' if first.get('inferred') else 'user'
    else:
        origin = 'routine/self'
    flags['flag_leak'] = len(leaks)
    flags['swallowed'] = len(swallowed)
    flags['shell_risk'] = len(risky)
    flags['translated'] = int(bool(src) and src_cjk >= 0.3 and msg_cjk < 0.05)
    flags['tokens_added'] = len(added)
    flags['imgs_dropped'] = max(0, src_imgs - fwd_imgs)
    flags['followups'] = sum(1 for m in bot_msgs if m['kind'] == 'followup')
    flags['corr_forwarded'] = len(corr_fwd)
    flags['user_direct'] = sum(1 for m in msgs if m['kind'] == 'user_direct')
    flags['peer'] = sum(1 for m in msgs if m['kind'] == 'peer')
    flags['approval_no_quote'] = len(approvals)
    flags['refusal'] = sum(1 for m in asst if REFUSAL.search(m['text']))
    flags['unverified'] = int(bool(asst) and bool(UNVERIFIED.search(asst[-1]['text'])))
    flags['unmatched'] = sum(1 for m in bot_msgs if not m.get('cmd'))
    return {
        'origin': origin, 'src': src, 'prompt': prompt, 'src_len': len(src), 'prompt_len': len(prompt),
        'expansion': round(len(prompt) / len(src), 1) if src else None, 'src_cjk': round(src_cjk, 2), 'prompt_cjk': round(msg_cjk, 2),
        'kept': kept_original(src, prompt) if src else None, 'src_imgs': src_imgs, 'fwd_imgs': fwd_imgs, 'tokens': added,
        'flags': flags, 'leaks': leaks, 'swallowed': swallowed, 'risky': risky, 'corr_fwd': corr_fwd, 'approvals': approvals,
        'asst_last': asst[-1]['text'] if asst else '', 'refusals': [m for m in asst if REFUSAL.search(m['text'])],
        'user_direct': [m for m in msgs if m['kind'] == 'user_direct'],
    }


def dup_dispatches(rows):
    """同一 bot 24 小时内派出开头 160 字相同的子线程：重复派发。"""
    out, seen = [], {}
    for r in rows:
        key = (r['bot'], re.sub(r'\s+', ' ', r['a']['prompt'][:160]).strip())
        if not key[1]:
            continue
        prev = seen.get(key)
        if prev and r['ts'] - prev['ts'] < 86400:
            out.append((prev, r))
        seen[key] = r
    return out


SCOPE_LABEL = {'all': '共性·所有 bot', 'multi': '共性·跨多个 bot', 'single': '单 bot'}
DOMINANT = 0.8   # 多个 bot 都有，但一个 bot 占了八成以上：仍按单 bot 看，标出来让人判断


def scope_of(hits, scanned):
    """一个信号在哪些 bot 上出现：hits = {bot 名: 次数}（0 的会被去掉），scanned = 本期扫描的 bot 数。
    返回 {scope, bots, dominant}：scope 是 all（扫到的 bot 全都有，且不止一个）/ multi（≥2 个）/ single（只有一个）。
    这只是预标注，归因后以人工判断为准：同一根因在两个 bot 上各出现一次也可能是共性，反之亦然。"""
    hits = {b: n for b, n in hits.items() if n}
    if not hits:
        return None
    total = sum(hits.values())
    top, top_n = max(hits.items(), key=lambda kv: kv[1])
    scope = 'single' if len(hits) == 1 else ('all' if len(hits) == scanned else 'multi')
    return {'scope': scope, 'bots': dict(sorted(hits.items(), key=lambda kv: -kv[1])),
            'dominant': top if scope != 'single' and top_n / total >= DOMINANT else None}


def scope_tag(s, scanned):
    """samples.md 标题后的范围标注。只扫了一个 bot 时判断不了共性，照实写。"""
    if not s:
        return ''
    if scanned <= 1:
        return f"〔单 bot：{next(iter(s['bots']))}；本期只扫了 1 个 bot，判断不了共性〕"
    who = '、'.join(f'{b} {n}' for b, n in s['bots'].items())
    extra = f"，{s['dominant']} 占八成以上" if s['dominant'] else ''
    return f"〔{SCOPE_LABEL[s['scope']]}：{who}{extra}〕"


def clip(s, n):
    s = re.sub(r'\s+', ' ', s or '').strip()
    return s if len(s) <= n else s[:n] + '…'


def ctx(rx, text, n=70):
    """命中处前后各 n 字。"""
    m = rx.search(text or '')
    if not m:
        return clip(text, 2 * n)
    a, b = max(0, m.start() - n), min(len(text), m.end() + n)
    return ('…' if a else '') + clip(text[a:b], 3 * n) + ('…' if b < len(text) else '')


def main():
    ap = argparse.ArgumentParser(description='bot-retro 只读扫描')
    ap.add_argument('--since', required=True, help='起点，ISO 日期或时间')
    ap.add_argument('--until', help='终点（不含）；只写日期时含当天')
    ap.add_argument('--bot', action='append', help='只看这些 bot（名字或 id），可重复')
    ap.add_argument('--out', help='输出目录，默认 $BOT_RETRO_DIR/<年>-W<周>')
    ap.add_argument('--samples', type=int, default=int(CFG.get('samples_per_kind') or 6))
    args = ap.parse_args()
    since, until = window(args)
    if args.out:
        out = os.path.expanduser(args.out)
    else:
        y, w, _ = dt.date.fromtimestamp(until - 1).isocalendar()
        out = os.path.join(BOT_RETRO_DIR, f'{y}-W{w:02d}')
    paths.refuse_repo_out(out, '$BOT_RETRO_DIR（默认 $RSTACK_HOME/bot-retro）')  # 先检查再建目录，免得在仓库里留下空目录
    os.makedirs(out, exist_ok=True)

    try:
        data = bd.Data(bd.userdata_dir(CFG), since, until, set(args.bot or CFG.get('bots') or []) or None)
        rows, turns, per_bot, excluded = collect(data)
    except FileNotFoundError as e:
        sys.exit(f'找不到 T3 数据库：{e}。用 T3_USERDATA / T3CODE_HOME 或配置 t3_userdata 指到 T3 Code 的 userdata 目录。')
    except bd.DataError as e:
        sys.exit(f'bot-retro：{e}')
    report(data, rows, turns, per_bot, excluded, since, until, out, args.samples)


def collect(data):

    rows, turns, per_bot, excluded = [], [], {}, []
    for bid, bot in data.bots.items():
        name = bot['name']
        chat = data.chat(bid)
        user_in = [m for m in chat if m['role'] == 'user' and data.in_window(m['ts'])]
        errors = [m for m in chat if m['role'] == 'error' and data.in_window(m['ts'])]
        for m in user_in:
            label = 'corr' if USER_CORR.search(m['text']) else ('obs' if USER_OBS.search(m['text']) else '')
            turns.append((m['ts'], name, label, m['imgs'], m['text']))
        cmds = [c for c in data.commands(bid) if data.in_window(c['start'])]
        sel = bd.jload(bot.get('model_selection'), {}) or {}
        settings = bd.jload(bot.get('settings'), {}) or {}
        sel = sel if isinstance(sel, dict) else {}
        settings = settings if isinstance(settings, dict) else {}
        rc = collections.Counter(r['status'] for r in data.role_changes(bid) if data.in_window(r['ts']))
        role = data.instructions_text(bid) or ''  # 新版 instructions.md，旧版 role.md；role_* 键名沿用，跨期可比
        edits = [c for c in data.instructions_commands(bid) if data.in_window(c[0])]
        mem = data.memory_entries(bid)
        per_bot[name] = {
            'bot_model': sel.get('model'), 'bot_options': {o.get('id'): o.get('value') for o in sel.get('options') or [] if isinstance(o, dict)},
            'thread_model': (settings.get('threadModel') or {}).get('model'),
            'role_chars': len(role), 'role_rules': len(re.findall(r'^\s*[-*] ', role, re.M)),
            'role_has_workers': bool(re.search(r'^##\s*For workers', role, re.M | re.I)),
            'role_changes_approved': rc['approved'], 'role_changes_pending': rc['open'],
            'role_changes_rejected': rc['declined'] + rc['expired'],
            # 新版 instructions add/edit 直接生效、不进 questions，按 bot 工作线程里的命令数
            'instructions_direct_edits': sum(1 for c in edits if c[2]), 'instructions_edit_failed': sum(1 for c in edits if not c[2]),
            'memory_layout': 'legacy-table' if mem and mem[0]['legacy'] else 'files', 'memory_entries': len(mem),
            'memory_index_bytes': len((data.memory_index(bid) or '').encode('utf-8')),
            'user_msgs': len(user_in), 'user_imgs': sum(m['imgs'] for m in user_in),
            'user_corr_pre': sum(1 for t in turns if t[1] == name and t[2] == 'corr'),
            'user_obs_pre': sum(1 for t in turns if t[1] == name and t[2] == 'obs'),
            'bot_turn_failed': sum(1 for m in errors if 'failed' in m['text']),
            'bot_turn_no_reply': sum(1 for m in errors if 'without a reply' in m['text']),
            't3bot_cmds': len(cmds), 't3bot_cmd_failed': sum(1 for c in cmds if c['exit'] not in (0, None)),
        }
        for t in data.threads(bid):
            if not data.in_window(t['ts']):
                continue
            ch = data.chain(bid, t)
            a = analyze_chain(ch)
            # 标题也要看：正文里的关键词可能被 shell 吞掉
            if RETRO_THREAD.search(a['prompt'][:2000]) or RETRO_THREAD.search(ch['meta']['title'] or ''):
                excluded.append(bd.short(t['thread_id']))
                continue
            rows.append({'bot': name, 'ts': t['ts'], 'tid': t['thread_id'], 'item': t.get('item_id'), 'status': t.get('status'),
                         'title': ch['meta']['title'], 'model': ch['meta']['model'], 'a': a})
    return rows, turns, per_bot, excluded


def report(data, rows, turns, per_bot, excluded, since, until, out, N):
    # ---- 汇总 ----
    def agg(rs, b=None):
        n = len(rs)
        fl = collections.Counter()
        for r in rs:
            for k, v in r['a']['flags'].items():
                fl[k + '_threads'] += 1 if v else 0
                fl[k + '_total'] += v
        user_rs = [r for r in rs if r['a']['origin'] == 'user']   # 转述指标只看同回合原话，推断的单独计数
        inferred = sum(1 for r in rs if r['a']['origin'] == 'user_inferred')
        exp = sorted(r['a']['expansion'] for r in user_rs if r['a']['expansion'] is not None)
        kept = [r['a']['kept'] for r in user_rs if r['a']['kept'] is not None]
        src_imgs = sum(r['a']['src_imgs'] for r in rs)
        m = {
            'dispatches': n, 'from_user': len(user_rs), 'from_user_inferred': inferred,
            'from_routine_or_self': n - len(user_rs) - inferred,
            'avg_prompt_len': round(sum(r['a']['prompt_len'] for r in rs) / n) if n else 0,
            'median_expansion': exp[len(exp) // 2] if exp else None,
            'avg_kept_original': round(sum(kept) / len(kept), 2) if kept else None,
            'imgs_from_user': src_imgs, 'imgs_forwarded': sum(r['a']['fwd_imgs'] for r in rs),
            'flags': dict(sorted(fl.items())),
        }
        if n:
            m['rates_per_10_dispatches'] = {k[:-8]: round(v * 10 / n, 1) for k, v in sorted(fl.items()) if k.endswith('_threads')}
        return m

    dups = dup_dispatches(sorted(rows, key=lambda r: r['ts']))
    metrics = {
        'version': METRICS_VERSION,
        'window': {'since': dt.datetime.fromtimestamp(since).astimezone().isoformat(timespec='minutes'),
                   'until': dt.datetime.fromtimestamp(until).astimezone().isoformat(timespec='minutes')},
        'bots': {},
        'total': agg(rows),
        'duplicate_dispatches': len(dups),
        'excluded_retro_threads': excluded,
    }
    for name, pb in per_bot.items():
        rs = [r for r in rows if r['bot'] == name]
        pb.update(agg(rs))
        um = pb['user_msgs']
        pb['rates_per_100_user_msgs'] = {k: round(pb[k] * 100 / um, 1) for k in ('user_corr_pre', 'user_obs_pre', 'bot_turn_failed', 'bot_turn_no_reply')} if um else {}
        metrics['bots'][name] = pb

    # ---- 范围：每个信号是共性（多个 / 所有 bot）还是单 bot ----
    scanned = len(per_bot)
    sig = collections.defaultdict(dict)
    for name, pb in per_bot.items():
        for k, v in pb['flags'].items():
            if k.endswith('_threads'):
                sig[k[:-8]][name] = v
        for k in ('user_corr_pre', 'user_obs_pre', 'bot_turn_failed', 'bot_turn_no_reply', 't3bot_cmd_failed'):
            sig[k][name] = pb[k]
    for _, b in dups:
        sig['duplicate_dispatches'][b['bot']] = sig['duplicate_dispatches'].get(b['bot'], 0) + 1
    sig['followups_ge3'] = dict(collections.Counter(r['bot'] for r in rows if r['a']['flags']['followups'] >= 3))
    metrics['scope'] = {'bots_scanned': scanned,
                        'signals': {k: s for k, s in sorted((k, scope_of(v, scanned)) for k, v in sig.items()) if s}}
    with open(os.path.join(out, 'metrics.json'), 'w', encoding='utf-8') as f:
        json.dump(metrics, f, ensure_ascii=False, indent=1)

    # ---- chains.tsv ----
    fl_keys = list(rows[0]['a']['flags']) if rows else []
    with open(os.path.join(out, 'chains.tsv'), 'w', encoding='utf-8') as f:
        f.write('\t'.join(['time', 'bot', 'thread', 'item', 'status', 'model', 'origin', 'src_len', 'prompt_len', 'expansion', 'kept',
                           'src_cjk', 'prompt_cjk', 'src_imgs', 'fwd_imgs'] + fl_keys + ['tokens', 'title']) + '\n')
        for r in sorted(rows, key=lambda r: r['ts']):
            a = r['a']
            f.write('\t'.join(str(x) for x in [bd.fmt_ts(r['ts']), r['bot'], bd.short(r['tid']), r['item'] or '', r['status'], r['model'] or '',
                                                a['origin'], a['src_len'], a['prompt_len'], a['expansion'] or '', '' if a['kept'] is None else round(a['kept'], 2),
                                                a['src_cjk'], a['prompt_cjk'], a['src_imgs'], a['fwd_imgs']]
                              + [a['flags'][k] for k in fl_keys] + [' '.join(a['tokens'][:12]), clip(r['title'], 80)]) + '\n')

    # ---- turns.tsv ----
    with open(os.path.join(out, 'turns.tsv'), 'w', encoding='utf-8') as f:
        f.write('time\tbot\tlabel\timgs\ttext\n')
        for ts, name, label, imgs, text in sorted(turns):
            f.write(f'{bd.fmt_ts(ts)}\t{name}\t{label}\t{imgs}\t{clip(text, 300)}\n')

    # ---- samples.md ----
    sec = []

    def section(title, hint, items, bots=()):
        """bots：每条样本所属的 bot（和 items 一一对应），用来在标题后标「共性 / 单 bot」。"""
        if not items:
            return
        tag = scope_tag(scope_of(collections.Counter(bots), scanned), scanned) if bots else ''
        sec.append(f'## {title}（{len(items)}）{tag}\n\n{hint}\n')
        for line in items[:N]:
            sec.append(line)
        sec.append('')

    def head(r):
        return f"- `{bd.short(r['tid'])}` {bd.fmt_ts(r['ts'])} {r['bot']} · {clip(r['title'], 50)}"

    by = lambda k: [r for r in rows if r['a']['flags'][k]]

    def rsec(title, hint, rs, fmt):
        """按线程行出样本：标题后的范围标注按这些行所属的 bot 算。"""
        section(title, hint, [fmt(r) for r in rs], [r['bot'] for r in rs])

    rsec('参数名漏进正文', '机制层：t3bot 命令拼接。', by('flag_leak'), lambda r: f"{head(r)}\n  > {clip(r['a']['leaks'][0]['text'], 160)}")
    rsec('疑似被 shell 吞掉的内联代码', '机制层：派活文本经 shell 参数传递。对照 chain.py 看命令原文确认。',
         by('swallowed'), lambda r: f"{head(r)}\n  > {ctx(SWALLOWED, r['a']['swallowed'][0]['text'], 60)}")
    rsec('命令里有会被 shell 展开的字符', '机制层隐患：反引号或 $( 在双引号里，内容会被当命令执行或吞掉。',
         by('shell_risk'), lambda r: f"{head(r)} · {','.join(shell_risk(r['a']['risky'][0]['cmd']['input']))}")
    section('重复派发', '机制层或流程层：失败后没确认上一次状态就重派。',
            [f"- `{bd.short(a['tid'])}` → `{bd.short(b['tid'])}` {bd.fmt_ts(b['ts'])} {b['bot']} · {clip(b['title'], 50)}" for a, b in dups],
            [b['bot'] for _, b in dups])
    rsec('bot 自己加的设计取值', '约束层：用户原话里没有、bot 写进派活的类名 / 像素 / 色值。看用户之后是否推翻。',
         sorted(by('tokens_added'), key=lambda r: -r['a']['flags']['tokens_added']),
         lambda r: f"{head(r)} · {' '.join(r['a']['tokens'][:10])}\n  原话：{clip(r['a']['src'], 120)}")
    rsec('原话被翻译', '约束层：中文原话被改写成英文派活，语气和审美线索丢失。',
         by('translated'), lambda r: f"{head(r)} · 原话保留 {r['a']['kept']}\n  原话：{clip(r['a']['src'], 120)}")
    rsec('截图没转给子线程', '机制层（CLI 不支持附件）或约束层（bot 没带）：用户发了图，子线程没收到。',
         by('imgs_dropped'), lambda r: f"{head(r)} · 用户 {r['a']['src_imgs']} 张 / 转发 {r['a']['fwd_imgs']} 张")
    rsec('碎片化追加', '流程层：追加 ≥3 次，子线程只看得到增量。看是否该用 --fresh 重写完整规格或另开线程。',
         [r for r in rows if r['a']['flags']['followups'] >= 3],
         lambda r: f"{head(r)} · 追加 {r['a']['flags']['followups']} 次，其中纠正 {r['a']['flags']['corr_forwarded']} 次")
    rsec('用户的纠正被转发成返工', '约束层 / 验收：用户看结果后纠正，bot 转发给子线程。归因看最初派活缺了什么、多了什么。',
         by('corr_forwarded'), lambda r: f"{head(r)}\n  用户：{clip(r['a']['corr_fwd'][0]['source'][0]['text'], 140)}")
    rsec('用户绕过 bot 直接进子线程', '约束层：bot 漏了隐含约束，用户只好自己补。',
         by('user_direct'), lambda r: f"{head(r)}\n  用户：{clip(r['a']['user_direct'][0]['text'], 140)}")
    rsec('转达批准没带原话', '信任边界：子线程无法确认批准来自用户。',
         by('approval_no_quote'), lambda r: f"{head(r)}\n  > {ctx(APPROVAL, r['a']['approvals'][0]['text'], 50)}")
    rsec('子线程拒绝执行转来的指令', '信任边界：看是缺原话引用，还是确实不该执行。',
         by('refusal'), lambda r: f"{head(r)}\n  > {ctx(REFUSAL, r['a']['refusals'][0]['text'])}")
    rsec('子线程交付时自称没验证', '验收：最后一条回复承认没在目标环境看过效果。',
         by('unverified'), lambda r: f"{head(r)}\n  > {ctx(UNVERIFIED, r['a']['asst_last'])}")
    rsec('对不上派活命令的消息', '口径：bot_data 没把派活消息对上 t3bot 命令，这些链路的原话缺失；数量多就先修脚本。',
         by('unmatched'), head)
    obs = [t for t in turns if t[2] == 'obs']
    section('用户追问进度 / 没回复', '机制层：bot 回合失败、卡住或没回。结合 bot_turn_failed 看。',
            [f"- {bd.fmt_ts(t[0])} {t[1]}：{clip(t[4], 120)}" for t in obs], [t[1] for t in obs])
    with open(os.path.join(out, 'samples.md'), 'w', encoding='utf-8') as f:
        f.write(f"# bot-retro 样本 {metrics['window']['since']} → {metrics['window']['until']}\n\n"
                f"每类最多 {N} 条，`chain.py <线程短 id>` 看完整链路。标题后〔〕是范围预标注（本期扫了 {scanned} 个 bot）："
                f"共性·所有 bot / 共性·跨多个 bot / 单 bot，后面是各 bot 的命中数；归因后以人工判断为准。\n\n" + '\n'.join(sec))

    t = metrics['total']
    print(f"窗口 {metrics['window']['since']} → {metrics['window']['until']}；bot {len(per_bot)} 个，子线程 {t['dispatches']}"
          f"（来自用户 {t['from_user']}，跨回合推断 {t['from_user_inferred']}），"
          f"用户消息 {sum(p['user_msgs'] for p in per_bot.values())}，排除复盘线程 {len(excluded)}")
    sigs = metrics['scope']['signals']
    for k, v in (t.get('rates_per_10_dispatches') or {}).items():
        if v:
            print(f'  {k}: {v} / 10 次派活  {scope_tag(sigs.get(k), scanned)}')
    for k in ('duplicate_dispatches', 'bot_turn_failed', 'bot_turn_no_reply', 't3bot_cmd_failed', 'user_corr_pre', 'user_obs_pre'):
        if sigs.get(k):
            print(f"  {k}: {sum(sigs[k]['bots'].values())} 次  {scope_tag(sigs[k], scanned)}")
    print(f'产物：{out}')


if __name__ == '__main__':
    main()
