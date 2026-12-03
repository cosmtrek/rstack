#!/usr/bin/env python3
"""bot workspace 体检：只读检查每个 bot 的 role、memory、notes/、skills/ 和 items，给出整理建议，不删改任何东西。

用法: python3 -I workspace.py [--bot <名字或 id>]... [--out <目录>] [--json]
产物（默认写 $BOT_RETRO_DIR/<年>-W<周>/，和 scan.py 同一期目录）:
  workspace.md    每个 bot 一节：现状数字 + 建议（标「建议」的都要人工确认后再改）
  workspace.json  同样的内容，结构化，下期对比用

检查项（阈值可在配置的 "workspace" 里改，见 config.example.json）:
- role：规则条数、长度（上限 ROLE_CHARS）；派过活却没有 `## For workers`；主规则里写的是子线程该做的事（应搬进 For workers），
  或 For workers 里写的是 bot 自己的动作（应搬回主规则）；两条规则字面高度相似（疑似重复），或话题相近但一条要求、一条禁止（疑似冲突）。
- memory：总字节数占 MEMORY_BYTES 的比例；像行为规则的条目（「以后 / 每次 / 必须 / 不要」，应写进 role）；
  带过期日期或「临时 / 目前 / 本周」这类时效词的条目（疑似过时）。
- notes/：超过 stale_days 没改的、单个超过 note_kb 的；文件数超过 packet 只列出的最新 NOTES_LISTED 个时，旧的 bot 已经看不到。
- skills/：各 bot 私有技能和共享 bots/skills/ 的分布；同名或描述相近的私有技能出现在多个 bot（适合升为共享）；
  私有技能和共享技能同名（私有的会遮住共享的）；没有 description；窗口内 bot 工作线程里从没提到过、且文件也很久没改（疑似失效）；
  正文里引用的本机路径已不存在。
- items：open / waiting 且没搁置、超过 item_days 没更新的事项（僵尸事项），附关联子线程的状态。

只读：两个库用 mode=ro 打开，文件只读不写；产物只写私有目录，落在 rstack 仓库里会拒绝。
"""
import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bd = _load('bot_data', os.path.join(HERE, 'bot_data.py'))
paths = _load('rstack_paths', os.path.join(HERE, '..', '..', 'agent-retro', 'scripts', 'rstack_paths.py'))

BOT_RETRO_DIR = os.path.expanduser(os.environ.get('BOT_RETRO_DIR') or os.path.join(paths.RSTACK_HOME, 'bot-retro'))
# 和 T3 Code 服务端保持一致（apps/server/src/fork/bot）：role 上限、memory 上限、packet 列出的笔记数
ROLE_CHARS = 20_000
MEMORY_BYTES = 4_096
NOTES_LISTED = 20
DEFAULTS = {'stale_days': 30, 'note_kb': 100, 'item_days': 14, 'skill_window_days': 30,
            'memory_warn': 0.75, 'dup_ratio': 0.6, 'conflict_overlap': 0.35}

WORKERS = re.compile(r'^##\s*For workers\b.*$', re.M | re.I)
SECTION = re.compile(r'^##\s', re.M)
LIST_ITEM = re.compile(r'^\s*(?:[-*+]|\d+[.)])\s+(.*)$')
# 子线程该做的事：交付证据、自审、测试、在目标环境验证
WORKER_HINT = re.compile(r'截图|视觉(校验|复审)|自审|交付(前|时)|目标环境|真机|模拟器|跑测试|单测|typecheck|lint|'
                         r'\bscreenshot|\bself-review|\bbefore (you )?(hand|deliver)|\brun (the )?tests?\b', re.I)
# bot 自己的动作：派活、转述、审批、管 item / routine / role
BOT_HINT = re.compile(r'派活|转述|转达|thread (start|send)|t3bot|\brole\b|\bitem\b|routine|告诉用户|问用户|向用户确认|'
                      r'审批|\bdispatch|\btell the user', re.I)
NEG = re.compile(r'不要|不能|不许|禁止|别|无需|不必|\bnever\b|\bdon\'?t\b|\bdo not\b|\bavoid\b', re.I)
POS = re.compile(r'必须|一定要|务必|总是|每次都|\balways\b|\bmust\b', re.I)
# memory 里像规则的条目：说的是「以后怎么做」，不是「查到的事实」
RULE_HINT = re.compile(r'以后|今后|每次|必须|务必|不要|不能|应该|记得|优先|一律|严格|只关注|不跟进|\balways\b|\bnever\b|\bshould\b|\bmust\b|'
                       r'\bdon\'?t\b|\bremember to\b', re.I)
TIMELY = re.compile(r'临时|暂时|目前|当前|现在|正在|本周|这周|今天|明天|下周|待(办|定|确认|合入|发版)|TODO|WIP|'
                    r'\bfor now\b|\bcurrently\b|\btemporar', re.I)
DATE = re.compile(r'\b(20\d\d)-(\d{1,2})-(\d{1,2})\b')
FRONT = re.compile(r'^---\s*\n(.*?)\n---', re.S)
LOCAL_PATH = re.compile(r'(?<![\w./~$-])(~/[^\s`\'")<>\]]+|/(?:home|root|data|Users|opt|srv|var|etc)/[^\s`\'")<>\]]+)')


def load_config():
    configured = os.environ.get('BOT_RETRO_CONFIG')
    try:
        return bd.load_config(configured or os.path.join(paths.CONFIG_DIR, 'bot-retro.json'), bool(configured))
    except bd.DataError as e:
        sys.exit(str(e))


def bigrams(s):
    s = re.sub(r'[\s\W_]+', '', s.lower())
    return {s[i:i + 2] for i in range(len(s) - 1)} or ({s} if s else set())


def overlap(a, b):
    """重合度（交集 / 较短一方）：一短一长的两条规则谈同一件事时，jaccard 会被长的一方稀释。"""
    x, y = bigrams(a), bigrams(b)
    return len(x & y) / min(len(x), len(y)) if x and y else 0.0


def jaccard(a, b):
    x, y = bigrams(a), bigrams(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def clip(s, n=60):
    s = ' '.join(str(s).split())
    return s if len(s) <= n else s[:n - 1] + '…'


def days_since(ts, now):
    return None if ts is None else int((now - ts) // 86400)


# ---- role ----
def split_role(role):
    """(主规则文本, For workers 文本)；For workers 段到下一个 ## 小节或结尾为止。"""
    m = WORKERS.search(role)
    if not m:
        return role, None
    nxt = SECTION.search(role, m.end())
    end = nxt.start() if nxt else len(role)
    return role[:m.start()] + role[end:], role[m.end():end]


def rules(text):
    return [m.group(1).strip() for m in (LIST_ITEM.match(line) for line in (text or '').splitlines()) if m]


def check_role(role, dispatched, th):
    main_text, workers_text = split_role(role)
    main, workers = rules(main_text), rules(workers_text)
    out = {'chars': len(role), 'chars_limit': ROLE_CHARS, 'main_rules': len(main),
           'workers_rules': len(workers), 'has_workers': workers_text is not None, 'advice': []}
    adv = out['advice']
    if not role.strip():
        adv.append('role 是空的：至少写清这个 bot 负责什么')
        return out
    if len(role) > ROLE_CHARS * 0.8:
        adv.append(f'role {len(role)} 字符，接近上限 {ROLE_CHARS}：合并同类规则，事例移出 role')
    if workers_text is None and dispatched:
        adv.append(f'派过 {dispatched} 个子线程但没有 `## For workers` 段：子线程该做的事（交付证据、自审）只能靠 bot 每次手写进 prompt')
    for r in main:
        if WORKER_HINT.search(r) and not BOT_HINT.search(r):
            adv.append(f'疑似放错位置（主规则里写的是子线程该做的事，考虑搬进 For workers）：{clip(r)}')
    for r in workers:
        if BOT_HINT.search(r) and not WORKER_HINT.search(r):
            adv.append(f'疑似放错位置（For workers 里写的是 bot 自己的动作，子线程用不上，考虑搬回主规则）：{clip(r)}')
    tagged = [('主', r) for r in main] + [('W', r) for r in workers]
    for i in range(len(tagged)):
        for j in range(i + 1, len(tagged)):
            (sa, a), (sb, b) = tagged[i], tagged[j]
            sim = jaccard(a, b)
            where = '主规则和 For workers 之间' if sa != sb else ('主规则内' if sa == '主' else 'For workers 内')
            if sim >= th['dup_ratio']:
                adv.append(f'疑似重复（{where}，相似度 {sim:.2f}）：「{clip(a, 40)}」/「{clip(b, 40)}」')
            elif overlap(a, b) >= th['conflict_overlap'] and bool(NEG.search(a)) != bool(NEG.search(b)) and (POS.search(a) or POS.search(b)):
                adv.append(f'疑似冲突（{where}，话题相近但一条要求一条禁止，人工看）：「{clip(a, 40)}」/「{clip(b, 40)}」')
    return out


# ---- memory ----
def check_memory(rows, now, th):
    total = sum(len(r['text'].encode('utf-8')) for r in rows)
    out = {'entries': len(rows), 'bytes': total, 'limit': MEMORY_BYTES, 'ratio': round(total / MEMORY_BYTES, 2), 'advice': []}
    adv = out['advice']
    if out['ratio'] >= th['memory_warn']:
        adv.append(f'memory 已用 {total}/{MEMORY_BYTES}B（{out["ratio"]:.0%}），满了 bot 就记不进新事实：合并同类、删过时的')
    for r in rows:
        t = r['text']
        if RULE_HINT.search(t):
            adv.append(f'#{r["id"]} 像行为规则（「怎么做」应写进 role，memory 只放查到的事实）：{clip(t)}')
        dates = []
        for y, mo, d in DATE.findall(t):
            try:
                dates.append(dt.datetime(int(y), int(mo), int(d)).timestamp())
            except ValueError:
                pass
        old = [x for x in dates if now - x > th['stale_days'] * 86400]
        if dates and len(old) == len(dates):
            adv.append(f'#{r["id"]} 里的日期都已超过 {th["stale_days"]} 天，疑似过时：{clip(t)}')
        elif TIMELY.search(t):
            adv.append(f'#{r["id"]} 带时效词，核实是否还成立：{clip(t)}')
    return out


# ---- notes ----
def check_notes(notes_dir, refs, now, th):
    files = []
    try:
        entries = [e for e in os.scandir(notes_dir) if e.is_file() and not e.name.startswith('.')]
    except OSError:
        entries = []
    for e in entries:
        st = e.stat()
        files.append({'name': e.name, 'bytes': st.st_size, 'age_days': days_since(st.st_mtime, now)})
    files.sort(key=lambda f: f['age_days'])
    out = {'count': len(files), 'bytes': sum(f['bytes'] for f in files), 'advice': []}
    adv = out['advice']
    if len(files) > NOTES_LISTED:
        hidden = [f['name'] for f in files[NOTES_LISTED:]]
        adv.append(f'{len(files)} 个笔记，packet 只列最新 {NOTES_LISTED} 个，bot 看不到的 {len(hidden)} 个：{", ".join(hidden[:5])}'
                   + (' …' if len(hidden) > 5 else ''))
    stale = [f for f in files if f['age_days'] > th['stale_days']]
    big = [f for f in files if f['bytes'] > th['note_kb'] * 1024]
    if stale:
        adv.append(f'{len(stale)} 个超过 {th["stale_days"]} 天没改，确认还要不要（没被 role / memory / items 引用的优先归档）：'
                   + ', '.join(f"{f['name']}（{f['age_days']} 天{'，未被引用' if f['name'] not in refs else ''}）" for f in stale[:8]))
    for f in big:
        adv.append(f'{f["name"]} {f["bytes"] // 1024}KB，超过 {th["note_kb"]}KB：子线程按路径读它会很费上下文，考虑拆分或只留摘要')
    kinds = {}
    for f in files:
        ext = os.path.splitext(f['name'])[1] or '(无后缀)'
        kinds[ext] = kinds.get(ext, 0) + 1
    out['by_ext'] = kinds
    return out


# ---- skills ----
def read_skill(path):
    try:
        with open(path, encoding='utf-8') as f:
            text = f.read()
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    m = FRONT.match(text)
    desc = ''
    if m:
        d = re.search(r'^description:\s*(.+)$', m.group(1), re.M)
        desc = d.group(1).strip().strip('"\'') if d else ''
    missing = sorted({p for p in LOCAL_PATH.findall(text) if '<' not in p and '*' not in p and '$' not in p and gone(p)})
    return {'desc': desc, 'mtime': mtime, 'bytes': len(text.encode('utf-8')), 'missing_paths': missing}


def gone(p):
    """路径和它的上一级目录都不存在才算失效：`logs/upgrade-` 这类文件名前缀、运行时才生成的文件不算。"""
    p = os.path.expanduser(p.rstrip('.,;:：，。'))
    return not os.path.exists(p) and not os.path.exists(os.path.dirname(p.rstrip('/')))


def list_skills(base):
    out = {}
    try:
        for e in os.scandir(base):
            if e.is_dir() and not e.name.startswith('.'):
                s = read_skill(os.path.join(e.path, 'SKILL.md'))
                if s:
                    out[e.name] = s
    except OSError:
        pass
    return out


def mentions(state_db, thread_id, name, since):
    """bot 工作线程里窗口内提到这个技能名的回合项数（命令、读文件、回复都算）。"""
    if not thread_id:
        return None
    try:
        return state_db.execute(
            'SELECT count(*) FROM orchestration_v2_projection_turn_items WHERE thread_id=? AND updated_at>=? AND payload_json LIKE ?',
            (thread_id, dt.datetime.fromtimestamp(since, dt.timezone.utc).isoformat().replace('+00:00', 'Z'), f'%{name}%')).fetchone()[0]
    except sqlite3.Error:
        return None


def check_skills(per_bot, shared, now, th):
    """per_bot: {bot 名: {'skills': {...}, 'used': {name: n}}}；返回 (分布表, 跨 bot 建议)。"""
    adv = []
    owners = {}
    for b, info in per_bot.items():
        for n in info['skills']:
            owners.setdefault(n, []).append(b)
    for n, bs in sorted(owners.items()):
        if len(bs) > 1:
            adv.append(f'私有技能 {n} 在 {len(bs)} 个 bot 里都有（{"、".join(bs)}）：内容一致就升为共享 bots/skills/{n}')
        if n in shared:
            adv.append(f'私有技能 {n}（{"、".join(bs)}）和共享技能同名：私有的会遮住共享的，确认是有意覆盖')
    items = [(b, n, s['desc']) for b, info in per_bot.items() for n, s in info['skills'].items() if s['desc']]
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            (b1, n1, d1), (b2, n2, d2) = items[i], items[j]
            if b1 != b2 and n1 != n2 and jaccard(d1, d2) >= th['dup_ratio']:
                adv.append(f'{b1}/{n1} 和 {b2}/{n2} 描述相近：可能是同一件事的两份，考虑合并成共享技能')
    return adv


def memory_dups(mem_by_bot, th):
    """多个 bot 的 memory 里内容相同或高度相似的条目：多半是共同约定，适合写进共享技能或所有 bot 的 role。"""
    flat = [(b, m) for b, rows in mem_by_bot.items() for m in rows]
    adv = []
    for i in range(len(flat)):
        for j in range(i + 1, len(flat)):
            (b1, m1), (b2, m2) = flat[i], flat[j]
            if b1 != b2 and jaccard(m1['text'], m2['text']) >= max(th['dup_ratio'], 0.8):
                adv.append(f'{b1} memory #{m1["id"]} 和 {b2} memory #{m2["id"]} 几乎相同：是共同约定就收进共享技能或共性 role 规则，'
                           f'各自 memory 里删掉：{clip(m1["text"], 40)}')
    return adv


def skill_advice(name, s, used, now, th, scope):
    adv = []
    if not s['desc']:
        adv.append(f'{scope}技能 {name} 没有 description：packet 里显示为 (no description)，bot 不知道何时该用')
    age = days_since(s['mtime'], now)
    if used == 0 and age > th['stale_days']:
        adv.append(f'{scope}技能 {name} 近 {th["skill_window_days"]} 天工作线程里没提到过、文件 {age} 天没改：疑似失效，确认还用不用')
    if s['missing_paths']:
        adv.append(f'{scope}技能 {name} 引用的本机路径已不存在（{len(s["missing_paths"])} 处，如 {clip(s["missing_paths"][0], 50)}）：疑似失效或路径过时')
    return adv


# ---- items ----
def check_items(rows, threads, now, th):
    by_item = {}
    for t in threads:
        if t.get('item_id') is not None:
            by_item.setdefault(t['item_id'], []).append(t.get('status') or '?')
    live = [r for r in rows if r['status'] in ('open', 'waiting') and not r.get('set_aside')]
    out = {'open': sum(r['status'] == 'open' for r in live), 'waiting': sum(r['status'] == 'waiting' for r in live),
           'set_aside': sum(1 for r in rows if r.get('set_aside') and r['status'] != 'done'), 'advice': []}
    for r in live:
        age = days_since(bd.parse_ts(r['updated_at']), now)
        if age is None or age <= th['item_days']:
            continue
        st = by_item.get(r['id'], [])
        hint = ('关联子线程都已停：' + '/'.join(sorted(set(st))) + '，多半可以 done') if st and 'running' not in st else \
               (f'关联 {len(st)} 个子线程' if st else '没有关联子线程')
        out['advice'].append(f'#{r["id"]} [{r["status"]}] {age} 天没更新（{hint}）：{clip(r["title"], 50)}')
    return out


def main():
    ap = argparse.ArgumentParser(description='bot workspace 只读体检')
    ap.add_argument('--bot', action='append', help='只看这些 bot（名字或 id），可重复')
    ap.add_argument('--out', help='输出目录，默认 $BOT_RETRO_DIR/<年>-W<周>')
    ap.add_argument('--json', action='store_true', help='终端打印 JSON 而不是摘要')
    args = ap.parse_args()

    cfg = load_config()
    th = {**DEFAULTS, **{k: v for k, v in (cfg.get('workspace') or {}).items() if k in DEFAULTS}}
    userdata = bd.userdata_dir(cfg)
    bots_dir = os.path.join(userdata, 'bots')
    bot_filter = set(args.bot or cfg.get('bots') or []) or None
    try:
        data = bd.Data(userdata, bot_filter=bot_filter)
    except (OSError, bd.DataError) as e:
        sys.exit(f'读 T3 数据失败：{e}')
    now = time.time()
    if args.out:
        out_dir = os.path.expanduser(args.out)
    else:
        y, w, _ = dt.date.today().isocalendar()
        out_dir = os.path.join(BOT_RETRO_DIR, f'{y}-W{w:02d}')
    paths.refuse_repo_out(out_dir, '$BOT_RETRO_DIR（默认 $RSTACK_HOME/bot-retro）')

    def q(sql, args=()):
        try:
            return [dict(r) for r in data.bots_db.execute(sql, args)]
        except sqlite3.Error:
            return []

    shared = list_skills(os.path.join(bots_dir, 'skills'))
    since = now - th['skill_window_days'] * 86400
    report = {'generated_at': dt.datetime.now().astimezone().isoformat(timespec='minutes'), 'thresholds': th,
              'shared_skills': sorted(shared), 'bots': {}}
    per_bot_skills = {}
    mem_by_bot = {}
    for bid, b in sorted(data.bots.items(), key=lambda kv: kv[1]['name']):
        name, wt = b['name'], b.get('work_thread_id')
        role = data.role_text(bid) or ''
        threads = data.threads(bid)
        mem = q('SELECT id, text FROM memory WHERE bot_id=? ORDER BY id', (bid,))
        mem_by_bot[name] = mem
        items = q('SELECT * FROM items WHERE bot_id=?', (bid,))
        routines = q('SELECT prompt, title FROM routines WHERE bot_id=?', (bid,))
        refs = role + '\n'.join(m['text'] for m in mem) + '\n'.join((i.get('note') or '') + (i.get('title') or '') for i in items) \
            + '\n'.join(r['prompt'] + r['title'] for r in routines)
        notes_dir = os.path.join(bots_dir, bid, 'workspace', 'notes')
        own = list_skills(os.path.join(bots_dir, bid, 'workspace', 'skills'))
        used = {n: mentions(data.state_db, wt, n, since) for n in list(own) + list(shared)}
        per_bot_skills[name] = {'skills': own, 'used': used}
        notes = check_notes(notes_dir, {n for n in os.listdir(notes_dir) if n in refs} if os.path.isdir(notes_dir) else set(), now, th)
        r = {
            'role': check_role(role, len(threads), th),
            'memory': check_memory(mem, now, th),
            'notes': notes,
            'skills': {'own': {n: {'desc': clip(s['desc'], 80), 'age_days': days_since(s['mtime'], now), 'mentions': used[n]}
                               for n, s in own.items()},
                       'advice': [a for n, s in own.items() for a in skill_advice(n, s, used[n], now, th, '私有')]},
            'items': check_items(items, threads, now, th),
        }
        report['bots'][name] = r
    # 共享技能：所有 bot 的工作线程都没提到过才算没用
    shared_adv = []
    for n, s in shared.items():
        counts = [v['used'].get(n) for v in per_bot_skills.values()]
        total = None if all(c is None for c in counts) else sum(c or 0 for c in counts)
        shared_adv += skill_advice(n, s, total, now, th, '共享')
    report['cross_bot'] = check_skills(per_bot_skills, shared, now, th) + shared_adv + memory_dups(mem_by_bot, th)

    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, 'workspace.json'), 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    md = render(report)
    with open(os.path.join(out_dir, 'workspace.md'), 'w', encoding='utf-8') as f:
        f.write(md)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(summary(report))
        print(f'\n明细：{os.path.join(out_dir, "workspace.md")}（只读体检，建议都要人工确认后再改）')


def count_advice(r):
    return sum(len(r[k]['advice']) for k in ('role', 'memory', 'notes', 'skills', 'items'))


def summary(rep):
    lines = [f'workspace 体检：{len(rep["bots"])} 个 bot，共享技能 {len(rep["shared_skills"])} 个']
    for name, r in rep['bots'].items():
        ro, me, no, it = r['role'], r['memory'], r['notes'], r['items']
        lines.append(f'- {name}：role {ro["main_rules"]}+{ro["workers_rules"]} 条/{ro["chars"]} 字符'
                     f'{"" if ro["has_workers"] else "（无 For workers）"}；memory {me["bytes"]}/{me["limit"]}B（{me["ratio"]:.0%}）；'
                     f'notes {no["count"]} 个/{no["bytes"] // 1024}KB；私有技能 {len(r["skills"]["own"])} 个；'
                     f'事项 open {it["open"]}、waiting {it["waiting"]}；建议 {count_advice(r)} 条')
    if rep['cross_bot']:
        lines.append(f'- 跨 bot / 共享技能：建议 {len(rep["cross_bot"])} 条')
    return '\n'.join(lines)


def render(rep):
    out = ['# bot workspace 体检', '', f'生成于 {rep["generated_at"]}。只读检查，下面的「建议」都要人工确认后再改；'
           'role 改动走 apply.py 出审批卡片，memory / notes / skills / items 让 bot 自己改或由用户手动处理。', '',
           summary(rep), '']
    for name, r in rep['bots'].items():
        out += [f'## {name}', '']
        for key, title in (('role', 'role'), ('memory', 'memory'), ('notes', 'notes/'), ('skills', 'skills/'), ('items', 'items')):
            sec = r[key]
            facts = {k: v for k, v in sec.items() if k not in ('advice', 'own')}
            out.append(f'### {title}')
            out.append('')
            out.append('- 现状：' + '，'.join(f'{k}={v}' for k, v in facts.items()))
            if key == 'skills':
                for n, s in sec['own'].items():
                    out.append(f'- {n}：{s["age_days"]} 天前改过，近窗口提到 {s["mentions"]} 次；{s["desc"] or "(无 description)"}')
            out += [f'- 建议：{a}' for a in sec['advice']] or ['- 建议：无']
            out.append('')
    out += ['## 跨 bot / 共享技能', '', f'- 共享技能：{", ".join(rep["shared_skills"]) or "(无)"}']
    out += [f'- 建议：{a}' for a in rep['cross_bot']] or ['- 建议：无']
    return '\n'.join(out) + '\n'


if __name__ == '__main__':
    main()
