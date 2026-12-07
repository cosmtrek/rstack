#!/usr/bin/env python3
"""bot workspace 体检：只读检查每个 bot 的 Instructions、memory、skills/ 和 items，给出整理建议，不删改任何东西。

用法: python3 -I workspace.py [--bot <名字或 id>]... [--out <目录>] [--json]
产物（默认写 $BOT_RETRO_DIR/<年>-W<周>/，和 scan.py 同一期目录）:
  workspace.md    每个 bot 一节：现状数字 + 建议（标「建议」的都要人工确认后再改）
  workspace.json  同样的内容，结构化，下期对比用

按 T3 Code 0.1.14 起的结构读（instructions.md + workspace/memory/），旧版（role.md、memory 表、notes/）也能读，见 bot_data.py。
检查项（阈值可在配置的 "workspace" 里改，见 config.example.json）:
- instructions：长度（上限 INSTRUCTIONS_CHARS）；还留着旧版的 `## For workers` 小节（新版整份 Instructions 都带给子线程，这一节不再特殊）；
  夹带路径、ID、版本号这类事实（应放 memory）；两条规则字面高度相似（疑似重复），或话题相近但一条要求、一条禁止（疑似冲突）；
  窗口内 bot 自己跑了几次 `instructions add|edit`（新版直接生效，没有审批卡片）。
- 下沉检查：每条规则分成「管家调度」（并发、worktree、settle、合入 / 发版口令、巡检、派活方式，留在 Instructions）、
  「研发 / 验证规范」（截图验收、测试、lint、提交规范、脱敏……，应下沉到全局规则或项目规则）和「混合」（两者写在一句里，应拆开）。
  只写在 bot 里的研发规范只约束 bot 派出去的线程，用户直接开的线程看不到，两边行为会割裂。
  memory 里像规则的条目和私有技能也按同样口径看；已经写进全局 / 项目规则的，提示从 bot 里删掉重复的那份。
- memory：MEMORY.md 索引占 MEMORY_INDEX_BYTES 的比例；单个条目超过 MEMORY_ENTRY_BYTES（memory 线程改它会被回滚）；
  缺 name / description（memory 线程校验不过）、description 只是标题（索引里看不出何时该读）；迁移时合并成一份的旧 facts 条目太多该按话题拆；
  像行为规则的条目（应进 Instructions 或下沉）；带过期日期或「临时 / 目前 / 本周」这类时效词的条目；memory_log 里被回滚或被标记的改动。
- notes/（只在旧版没迁移时出现）：照旧版口径列出。
- skills/：各 bot 私有技能和共享 bots/skills/ 的分布；同名或描述相近的私有技能出现在多个 bot（适合升为共享）；
  私有技能和共享技能同名（私有的会遮住共享的）；没有 description；窗口内 bot 工作线程里从没提到过、且文件也很久没改（疑似失效）；
  正文里引用的本机路径已不存在；正文基本是研发规范、和 bot 调度无关（应下沉）。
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
# 和 T3 Code 服务端保持一致（apps/server/src/fork/bot）：
INSTRUCTIONS_CHARS = 20_000      # operations.ts INSTRUCTIONS_CHARS
MEMORY_INDEX_BYTES = 12 * 1024   # BotMemory.ts INDEX_BYTES：packet 里的 MEMORY.md 上限，超出的条目不进索引
MEMORY_ENTRY_BYTES = 16 * 1024   # memorySnapshot.ts MAX_BYTES：memory 线程写出超过它的条目会被回滚
LEGACY_MEMORY_BYTES = 4_096      # 旧版 memory 表上限
NOTES_LISTED = 20                # 旧版 packet 列出的笔记数
SKILLS_LISTED = 40               # BotFiles.listSkills：packet 最多列 40 个技能
DEFAULTS = {'stale_days': 30, 'note_kb': 100, 'item_days': 14, 'skill_window_days': 30,
            'memory_warn': 0.75, 'dup_ratio': 0.6, 'conflict_overlap': 0.35, 'covered_overlap': 0.6,
            'facts_bullets': 15, 'examples': 3}

WORKERS = re.compile(r'^##\s*For workers\b.*$', re.M | re.I)
LIST_ITEM = re.compile(r'^\s*(?:[-*+]|\d+[.)])\s+(.*)$')
NEG = re.compile(r'不要|不能|不许|禁止|别|无需|不必|\bnever\b|\bdon\'?t\b|\bdo not\b|\bavoid\b', re.I)
POS = re.compile(r'必须|一定要|务必|总是|每次都|\balways\b|\bmust\b', re.I)
# 管家调度：bot 自己怎么派活、管线程和事项、听哪些口令。留在 Instructions。
BUTLER_HINT = re.compile(r'并发|worktree|分支|settle|合入|合码|发版|推送|巡检|routine|例行|事项|\bitem\b|派活|派发|转述|转达|'
                         r'子线程|执行线程|开线程|thread (start|send)|t3bot|汇报|验收确认|向用户确认|问用户|告诉用户|反问|口令|用户说|'
                         r'同步上游|跟进(稳定版|上游|nightly)|默认放在|项目中|负责|管家|\bdispatch|\bhand ?off|\bsettle', re.I)
# 研发 / 验证规范：任何线程（包括用户自己开的）做这类活都该遵守的。应下沉到全局或项目规则。
DEV_HINT = re.compile(r'截图|视觉|\bUI\b|界面|样式|设计规范|对齐|间距|getBoundingClientRect|测试|单测|typecheck|类型检查|lint|knip|'
                      r'\bheavy\b|构建|编译|Playwright|dev server|Metro|device_list|\badb\b|远端验证|检查机|代码风格|注释|commit|提交信息|提交前|提交改动|\bPR\b|review|自审|复审|真机|模拟器|'
                      r'桌面(版|端)|移动(版|端)|实测|格式化|\bfmt\b|lockfile|依赖版本|脱敏|公开仓库|敏感|密钥|'
                      r'\bscreenshot|\btests?\b|\bself-review|\bverify', re.I)
# 像规则：说的是「以后怎么做」，不是「查到的事实」。STRONG 是用户口吻的硬性要求，memory 里只有它才提示搬去 Instructions；
# 研发规范的下沉检查用宽口径（RULE_HINT），「应使用」「需先」这类经验写法也算。
STRONG_RULE = re.compile(r'以后|今后|必须|务必|一律|严格|不要|不许|禁止|\balways\b|\bnever\b|\bmust\b|\bdon\'?t\b', re.I)
RULE_HINT = re.compile(r'以后|今后|每次|必须|务必|不要|不能|应该|应当|应使用|需[先按要]|先\S{1,20}再|改用|记得|优先|一律|严格|只关注|不跟进|'
                       r'\balways\b|\bnever\b|\bshould\b|\bmust\b|\bdon\'?t\b|\bremember to\b', re.I)
CODE = re.compile(r'`[^`]*`')
TIMELY = re.compile(r'临时(?!文件|目录|盘)|暂时|目前|当前|现在|正在|本周|这周|今天|明天|下周|待(办|定|确认|合入|发版)|TODO|WIP|'
                    r'\bfor now\b|\bcurrently\b|\btemporar', re.I)
# Instructions 里的事实：路径、uuid / 长 id、版本号、IP
FACT_HINT = re.compile(r'(?<![\w.])(?:~|/(?:home|root|data|Users|opt|srv|var|etc|tmp))/\S+|'
                       r'\b[0-9a-f]{8}-[0-9a-f]{4}-|\b[0-9a-f]{16,}\b|\bv?\d+\.\d+\.\d+(?:-[\w.]+)?\b|\b\d{1,3}(?:\.\d{1,3}){3}\b', re.I)
DATE = re.compile(r'\b(20\d\d)-(\d{1,2})-(\d{1,2})\b')
LOCAL_PATH = re.compile(r'(?<![\w./~$-])(~/[^\s`\'")<>\]]+|/(?:home|root|data|Users|opt|srv|var|etc)/[^\s`\'")<>\]]+)')
MIGRATED = re.compile(r'saved before the memory migration', re.I)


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


def rules(text):
    """列表项算一条规则；不在列表里的非空行（例如开头的职责描述）也算一条，标题行不算。"""
    out = []
    for line in (text or '').splitlines():
        m = LIST_ITEM.match(line)
        if m:
            out.append(m.group(1).strip())
        elif line.strip() and not line.lstrip().startswith('#'):
            out.append(line.strip())
    return out


# ---- 规则文件：全局 / 项目 ----
def read_text(p):
    try:
        with open(p, encoding='utf-8') as f:
            return f.read()
    except (OSError, UnicodeError):
        return None


def rule_chunks(text):
    """规则文件切成可比较的小块：列表项和段落。"""
    out, para = [], []
    for line in (text or '').splitlines():
        m = LIST_ITEM.match(line)
        if m or not line.strip() or line.lstrip().startswith('#'):
            if para:
                out.append(' '.join(para))
                para = []
            if m:
                out.append(m.group(1).strip())
            continue
        para.append(line.strip())
    if para:
        out.append(' '.join(para))
    return [c for c in out if len(c) >= 8]


def global_rule_files(cfg):
    """全局规则文件（按真实路径去重）：配置 global_rules，否则 $RSTACK_HOME/global/AGENTS.md、~/.claude/CLAUDE.md、~/.codex/AGENTS.md。"""
    cand = cfg.get('global_rules') or [os.path.join(paths.RSTACK_HOME, 'global', 'AGENTS.md'),
                                        '~/.claude/CLAUDE.md', '~/.codex/AGENTS.md']
    cand = [cand] if isinstance(cand, str) else cand
    seen, out = set(), []
    for c in cand:
        p = os.path.expanduser(str(c))
        if not os.path.isfile(p):
            continue
        rp = os.path.realpath(p)
        if rp not in seen:
            seen.add(rp)
            out.append(p)
    return out


def project_rule_files(root):
    """项目规则文件：仓库根的 AGENTS.md / CLAUDE.md（按真实路径去重）。"""
    seen, out = set(), []
    for n in ('AGENTS.md', 'CLAUDE.md'):
        p = os.path.join(root, n)
        if os.path.isfile(p) and os.path.realpath(p) not in seen:
            seen.add(os.path.realpath(p))
            out.append(p)
    return out


class Sink:
    """判断一条规则该留在 bot 还是下沉，以及下沉到哪、是否已经写进去了。"""

    def __init__(self, cfg, data, th):
        self.th = th
        self.global_files = global_rule_files(cfg)
        self.projects = data.projects()
        self.chunks = {}  # 文件 → 小块
        for p in self.global_files:
            self.chunks[p] = rule_chunks(read_text(p))
        self.project_files = {}
        for pid, pr in self.projects.items():
            if pr['root'] and os.path.isdir(pr['root']):
                fs = project_rule_files(pr['root'])
                self.project_files[pid] = fs
                for p in fs:
                    self.chunks.setdefault(p, rule_chunks(read_text(p)))

    @staticmethod
    def classify(text):
        """butler / dev / mixed / other。"""
        b, d = bool(BUTLER_HINT.search(text)), bool(DEV_HINT.search(text))
        return 'mixed' if b and d else 'dev' if d else 'butler' if b else 'other'

    def covered(self, text):
        """已经写进全局 / 项目规则的近似条款：(文件, 重合度) 或 None。中英文混写时字面比较会漏，以人工核对为准。"""
        best = None
        for p, chunks in self.chunks.items():
            for c in chunks:
                o = overlap(text, c)
                if o >= self.th['covered_overlap'] and (best is None or o > best[1]):
                    best = (p, o)
        return best

    def target(self, text, main_pid):
        """下沉到哪：规则里点名了某个项目 → 那个项目的规则；bot 的子线程大多在一个项目里 → 建议「全局或该项目」；否则全局。"""
        named = [pid for pid, pr in self.projects.items()
                 if pr['title'] and len(pr['title']) >= 3 and re.search(r'(?<![\w-])' + re.escape(pr['title']) + r'(?![\w-])', text, re.I)]
        glob = self.global_files[0] if self.global_files else '$RSTACK_HOME/global/AGENTS.md'
        if named:
            pid = named[0]
            return f'项目 {self.projects[pid]["title"]} 的规则（{self.proj_file(pid)}）'
        if main_pid and main_pid in self.projects:
            return f'全局规则（{glob}），只适用于 {self.projects[main_pid]["title"]} 的写进项目规则（{self.proj_file(main_pid)}）'
        return f'全局规则（{glob}）'

    def proj_file(self, pid):
        fs = self.project_files.get(pid) or []
        return fs[0] if fs else os.path.join(self.projects[pid]['root'] or '<项目根>', 'AGENTS.md')

    def advise(self, text, where, main_pid):
        """一条规则的下沉建议（没有就返回 None）和分类。"""
        kind = self.classify(text)
        if kind not in ('dev', 'mixed'):
            return kind, None
        cov = self.covered(text)
        if cov:
            return kind, (f'{where}和 {cov[0]} 里已有的条款重合（{cov[1]:.2f}）：确认是同一条后从 bot 里删掉，只留全局 / 项目那份：{clip(text)}')
        if kind == 'mixed':
            return kind, (f'{where}把研发 / 验证规范和 bot 的调度口令写在一句里：拆开，规范部分下沉到 {self.target(text, main_pid)}，'
                          f'bot 只留调度部分（例如「验收通过才合入」）：{clip(text)}')
        return kind, (f'{where}是通用的研发 / 验证规范，只写在 bot 里时用户直接开的线程看不到：建议下沉到 {self.target(text, main_pid)}，'
                      f'再从 bot 里删掉：{clip(text)}')


# ---- instructions ----
def check_instructions(text, dispatched, changes, sink, main_pid, th):
    rs = rules(text)
    out = {'chars': len(text), 'chars_limit': INSTRUCTIONS_CHARS, 'rules': len(rs),
           'legacy_workers_section': bool(WORKERS.search(text)), 'direct_edits_in_window': len(changes),
           'kinds': {}, 'advice': []}
    adv = out['advice']
    if not text.strip():
        adv.append('Instructions 是空的：至少写清这个 bot 负责什么')
        return out
    if len(text) > INSTRUCTIONS_CHARS * 0.8:
        adv.append(f'Instructions {len(text)} 字符，接近上限 {INSTRUCTIONS_CHARS}：合并同类规则，事例移出')
    if out['legacy_workers_section']:
        adv.append('还留着旧版的 `## For workers` 小节：新版把整份 Instructions 带给子线程（前面注明「派活规则不适用于你」），'
                   '这一节不再特殊；把其中的研发规范下沉到全局 / 项目规则，其余并回正文')
    failed = [c for c in changes if not c[2]]
    if failed:
        adv.append(f'窗口内 bot 跑了 {len(changes)} 次 instructions add/edit，其中 {len(failed)} 次失败：看 bot 工作线程里的报错')
    for r in rs:
        kind, a = sink.advise(r, 'Instructions 里这条', main_pid)
        out['kinds'][kind] = out['kinds'].get(kind, 0) + 1
        if a:
            adv.append(a)
        facts = [f for f in FACT_HINT.findall(r)]
        if facts:
            adv.append(f'Instructions 里夹带事实（{clip(facts[0], 30)}）：路径、ID、版本这类放 memory（让 bot `memory flush -`），'
                       f'Instructions 只写怎么做：{clip(r)}')
    for i in range(len(rs)):
        for j in range(i + 1, len(rs)):
            a, b = rs[i], rs[j]
            sim = jaccard(a, b)
            if sim >= th['dup_ratio']:
                adv.append(f'疑似重复（相似度 {sim:.2f}）：「{clip(a, 40)}」/「{clip(b, 40)}」')
            elif overlap(a, b) >= th['conflict_overlap'] and bool(NEG.search(a)) != bool(NEG.search(b)) and (POS.search(a) or POS.search(b)):
                adv.append(f'疑似冲突（话题相近但一条要求一条禁止，人工看）：「{clip(a, 40)}」/「{clip(b, 40)}」')
    return out


# ---- memory ----
def bullets(text):
    return [m.group(1).strip() for m in (LIST_ITEM.match(line) for line in (text or '').splitlines()) if m]


def limited(adv, label, hits, th, fmt):
    """同一类建议只列前几条，其余报数量，免得一份长报告把建议刷屏。"""
    if not hits:
        return
    n = th['examples']
    for h in hits[:n]:
        adv.append(fmt(h))
    if len(hits) > n:
        adv.append(f'{label}：另有 {len(hits) - n} 条同类，见文件')


def stale_dates(t, now, th):
    dates = []
    for y, mo, d in DATE.findall(t):
        try:
            dates.append(dt.datetime(int(y), int(mo), int(d)).timestamp())
        except ValueError:
            pass
    return bool(dates) and all(now - x > th['stale_days'] * 86400 for x in dates)


def check_memory(entries, index, log, legacy_rows, sink, main_pid, now, th):
    legacy = bool(entries) and entries[0]['legacy']
    total = sum(e['bytes'] for e in entries)
    out = {'layout': 'legacy-table' if legacy else 'files', 'entries': len(entries), 'bytes': total, 'advice': []}
    adv = out['advice']
    if legacy:
        out.update(limit=LEGACY_MEMORY_BYTES, ratio=round(total / LEGACY_MEMORY_BYTES, 2))
        adv.append('还是旧版 memory 表（T3 Code 0.1.14 之前）：升级后服务启动时会迁移成 workspace/memory/ 目录')
        if out['ratio'] >= th['memory_warn']:
            adv.append(f'memory 已用 {total}/{LEGACY_MEMORY_BYTES}B（{out["ratio"]:.0%}）：合并同类、删过时的')
    else:
        ib = len((index or '').encode('utf-8'))
        out.update(index_bytes=ib, index_limit=MEMORY_INDEX_BYTES, ratio=round(ib / MEMORY_INDEX_BYTES, 2),
                   by_type={}, log_restored=sum(1 for r in log if r.get('restored')), log_flagged=sum(1 for r in log if r.get('flagged')))
        for e in entries:
            out['by_type'][e['type'] or '(无)'] = out['by_type'].get(e['type'] or '(无)', 0) + 1
        if index is None and entries:
            adv.append('memory/ 下没有 MEMORY.md：packet 里看不到任何条目，等服务下次重建索引或检查 memory 线程')
        if out['ratio'] >= th['memory_warn']:
            adv.append(f'MEMORY.md 索引 {ib}/{MEMORY_INDEX_BYTES}B（{out["ratio"]:.0%}）：超出后后面的条目不进索引，bot 看不到；合并或删过时的条目')
        missing = [e['file'] for e in entries if index is not None and f'({e["file"]})' not in index
                   and f'({bd_quote(e["file"])})' not in index]
        if missing:
            adv.append(f'{len(missing)} 个条目不在 MEMORY.md 索引里（bot 不知道有它）：{", ".join(missing[:5])}')
        if legacy_rows:
            adv.append(f'memory 表里还剩 {legacy_rows} 行旧数据：迁移没清干净，确认已进 memory/ 后由维护 t3code 的人处理')
        if out['log_restored'] or out['log_flagged']:
            adv.append(f'近 {th["skill_window_days"]} 天 memory 线程有 {out["log_restored"]} 次改动被回滚、{out["log_flagged"]} 次被标记：'
                       '看 memory_log 的 file / source，多半是条目超长、缺 frontmatter 或含密钥')
    for e in entries:
        name = e['file'] or e['id']
        if not e['legacy']:
            if e['bytes'] > MEMORY_ENTRY_BYTES:
                adv.append(f'{name} {e["bytes"] // 1024}KB，超过 {MEMORY_ENTRY_BYTES // 1024}KB：memory 线程写出的超长条目会被回滚，它实际改不了这个文件；'
                           '拆成几个话题或只留摘要，原文放 skill 或项目文档')
            if not e['name'] or not e['description']:
                adv.append(f'{name} 缺 {"name" if not e["name"] else "description"}：memory 线程校验不过，这个条目的改动会被回滚')
            elif e['description'].lstrip().startswith('#') or e['description'].strip() == e['name'].strip():
                adv.append(f'{name} 的 description 只是标题（{clip(e["description"], 30)}）：索引里看不出什么时候该读它，'
                           '让 memory 线程改成一句「讲什么、何时用」')
            if MIGRATED.search(e['description']) and len(bullets(e['body'])) > th['facts_bullets']:
                adv.append(f'{name} 是迁移时合并的旧事实，有 {len(bullets(e["body"]))} 条：按话题拆成几个条目，索引才看得出各自讲什么')
        items = bullets(e['body']) if not e['legacy'] else [e['text']]
        report_like = e['type'] == 'reference'  # 参考资料 / 快照报告：不逐条当规则看，时效只汇总一句
        rule_like, dev_like, stale, timely = [], [], [], []
        for t in items:
            plain = CODE.sub(' ', t)  # 行内代码里的 `Restart=always` 这类不算
            a = None
            if not report_like and RULE_HINT.search(plain):
                _, a = sink.advise(t, f'{name} 里这条', main_pid)
                if a:
                    dev_like.append(a)
                elif STRONG_RULE.search(plain):
                    rule_like.append(t)
            if a:
                continue
            if stale_dates(plain, now, th):
                stale.append(t)
            elif TIMELY.search(plain):
                timely.append(t)
        limited(adv, f'{name} 里的研发规范', dev_like, th, lambda a: a)
        limited(adv, f'{name} 里像规则的条目', rule_like, th,
                lambda t: f'{name} 里这条像用户定的长期规则：是用户明确要求的就进 Instructions，是经验教训就留在 memory 或写进相关技能：{clip(t)}')
        if report_like and (stale or timely):
            adv.append(f'{name} 是参考资料 / 快照，{len(stale)} 处日期超过 {th["stale_days"]} 天、{len(timely)} 处带时效词：'
                       '确认还准就在开头标采集日期，过时就让 memory 线程更新或删掉')
        else:
            limited(adv, f'{name} 里的过期日期', stale, th, lambda t: f'{name} 里这条的日期都已超过 {th["stale_days"]} 天，疑似过时：{clip(t)}')
            limited(adv, f'{name} 里的时效词', timely, th, lambda t: f'{name} 里这条带时效词，核实是否还成立：{clip(t)}')
    return out


def bd_quote(name):
    """MEMORY.md 里链接用 encodeURIComponent 并转义括号（BotMemory.ts markdownLink）。"""
    from urllib.parse import quote
    return quote(name, safe="-_.!~*'").replace('(', '%28').replace(')', '%29')


# ---- notes（旧版） ----
def check_notes(notes_dir, refs, now, th):
    files = []
    try:
        entries = [e for e in os.scandir(notes_dir) if e.is_file() and not e.name.startswith('.')]
    except OSError:
        return None
    for e in entries:
        st = e.stat()
        files.append({'name': e.name, 'bytes': st.st_size, 'age_days': days_since(st.st_mtime, now)})
    files.sort(key=lambda f: f['age_days'])
    out = {'count': len(files), 'bytes': sum(f['bytes'] for f in files),
           'advice': ['还有旧版 notes/：新版服务启动时会迁进 memory/，这里还在说明没升级或迁移失败'] if files else []}
    adv = out['advice']
    if len(files) > NOTES_LISTED:
        hidden = [f['name'] for f in files[NOTES_LISTED:]]
        adv.append(f'{len(files)} 个笔记，旧版 packet 只列最新 {NOTES_LISTED} 个，bot 看不到的 {len(hidden)} 个：{", ".join(hidden[:5])}'
                   + (' …' if len(hidden) > 5 else ''))
    stale = [f for f in files if f['age_days'] > th['stale_days']]
    if stale:
        adv.append(f'{len(stale)} 个超过 {th["stale_days"]} 天没改：'
                   + ', '.join(f"{f['name']}（{f['age_days']} 天{'，未被引用' if f['name'] not in refs else ''}）" for f in stale[:8]))
    for f in files:
        if f['bytes'] > th['note_kb'] * 1024:
            adv.append(f'{f["name"]} {f["bytes"] // 1024}KB，超过 {th["note_kb"]}KB：考虑拆分或只留摘要')
    return out


# ---- skills ----
def read_skill(path):
    text = read_text(path)
    if text is None:
        return None
    fm, body = bd.frontmatter(text)
    missing = sorted({p for p in LOCAL_PATH.findall(text) if '<' not in p and '*' not in p and '$' not in p and gone(p)})
    dev = sorted({m.group(0).lower() for m in DEV_HINT.finditer(body)})
    return {'desc': str(fm.get('description') or ''), 'mtime': os.path.getmtime(path), 'bytes': len(text.encode('utf-8')),
            'missing_paths': missing, 'dev_terms': dev, 'butler': bool(BUTLER_HINT.search(body))}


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


def check_skills(per_bot, shared, th):
    """per_bot: {bot 名: {'skills': {...}, 'used': {name: n}}}；返回跨 bot 建议。"""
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


def skill_advice(name, s, used, now, th, scope):
    adv = []
    if not s['desc']:
        adv.append(f'{scope}技能 {name} 没有 description：packet 里只显示字节数，bot 不知道何时该用')
    age = days_since(s['mtime'], now)
    if used == 0 and age > th['stale_days']:
        adv.append(f'{scope}技能 {name} 近 {th["skill_window_days"]} 天工作线程里没提到过、文件 {age} 天没改：疑似失效，确认还用不用')
    if s['missing_paths']:
        adv.append(f'{scope}技能 {name} 引用的本机路径已不存在（{len(s["missing_paths"])} 处，如 {clip(s["missing_paths"][0], 50)}）：疑似失效或路径过时')
    if len(s['dev_terms']) >= 4 and not s['butler']:
        adv.append(f'{scope}技能 {name} 讲的基本是研发 / 验证规范（{"、".join(s["dev_terms"][:4])}），和 bot 调度无关：'
                   '只放在 bot 技能里时用户直接开的线程看不到，考虑改成项目文档 / 项目规则或全局技能')
    return adv


def cross_rules(rules_by_bot, th):
    """同一条研发规范出现在多个 bot：肯定是共同约定，下沉到全局规则。"""
    flat = [(b, r) for b, rs in rules_by_bot.items() for r in rs]
    adv = []
    for i in range(len(flat)):
        for j in range(i + 1, len(flat)):
            (b1, r1), (b2, r2) = flat[i], flat[j]
            if b1 != b2 and overlap(r1, r2) >= max(th['dup_ratio'], 0.7):
                adv.append(f'{b1} 和 {b2} 都写了近似的研发 / 验证规范：下沉到全局规则，两个 bot 里都删掉：{clip(r1, 50)}')
    return adv


def memory_dups(mem_by_bot, th):
    """多个 bot 的 memory 里内容几乎相同的条目（按列表项比）：多半是共同约定或共同事实。"""
    flat = [(b, e['file'] or e['id'], t) for b, es in mem_by_bot.items() for e in es
            for t in (bullets(e['body']) if not e['legacy'] else [e['text']]) if len(t) >= 12]
    adv = []
    for i in range(len(flat)):
        for j in range(i + 1, len(flat)):
            (b1, f1, t1), (b2, f2, t2) = flat[i], flat[j]
            if b1 != b2 and jaccard(t1, t2) >= max(th['dup_ratio'], 0.8):
                adv.append(f'{b1} {f1} 和 {b2} {f2} 有几乎相同的条目：是共同约定就下沉到全局规则或共享技能，各自 memory 里删掉：{clip(t1, 40)}')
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


def main_project(threads, since):
    """bot 近窗口派出的子线程里占八成以上的项目；没有就 None。"""
    recent = [t['project_id'] for t in threads if t.get('project_id') and (t['ts'] or 0) >= since] or \
             [t['project_id'] for t in threads if t.get('project_id')]
    if not recent:
        return None
    top = max(set(recent), key=recent.count)
    return top if recent.count(top) >= 0.8 * len(recent) else None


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

    sink = Sink(cfg, data, th)
    shared = list_skills(os.path.join(bots_dir, 'skills'))
    since = now - th['skill_window_days'] * 86400
    report = {'generated_at': dt.datetime.now().astimezone().isoformat(timespec='minutes'), 'thresholds': th,
              'rule_files': {'global': sink.global_files,
                             'projects': {sink.projects[p]['title']: fs for p, fs in sink.project_files.items() if fs}},
              'shared_skills': sorted(shared), 'bots': {}}
    per_bot_skills, mem_by_bot, dev_rules = {}, {}, {}
    for bid, b in sorted(data.bots.items(), key=lambda kv: kv[1]['name']):
        name, wt = b['name'], b.get('work_thread_id')
        text = data.instructions_text(bid) or ''
        threads = data.threads(bid)
        main_pid = main_project(threads, since)
        mem = data.memory_entries(bid)
        mem_by_bot[name] = mem
        legacy_rows = 0 if (mem and mem[0]['legacy']) else len(q('SELECT id FROM memory WHERE bot_id=?', (bid,)))
        items = q('SELECT * FROM items WHERE bot_id=?', (bid,))
        changes = [c for c in data.instructions_commands(bid) if (c[0] or 0) >= since]
        own = list_skills(os.path.join(bots_dir, bid, 'workspace', 'skills'))
        used = {n: mentions(data.state_db, wt, n, since) for n in list(own) + list(shared)}
        per_bot_skills[name] = {'skills': own, 'used': used}
        dev_rules[name] = [r for r in rules(text) if Sink.classify(r) in ('dev', 'mixed')]
        r = {
            'main_project': sink.projects.get(main_pid, {}).get('title') if main_pid else None,
            'instructions': check_instructions(text, len(threads), changes, sink, main_pid, th),
            'memory': check_memory(mem, data.memory_index(bid), data.memory_log(bid, since), legacy_rows, sink, main_pid, now, th),
            'skills': {'own': {n: {'desc': clip(s['desc'], 80), 'age_days': days_since(s['mtime'], now), 'mentions': used[n]}
                               for n, s in own.items()},
                       'advice': [a for n, s in own.items() for a in skill_advice(n, s, used[n], now, th, '私有')]},
            'items': check_items(items, threads, now, th),
        }
        if len(own) + len(shared) > SKILLS_LISTED:
            r['skills']['advice'].append(f'私有 + 共享技能共 {len(own) + len(shared)} 个，packet 只列 {SKILLS_LISTED} 个：合并或删掉不用的')
        notes_dir = os.path.join(bots_dir, bid, 'workspace', 'notes')
        if os.path.isdir(notes_dir):
            refs = text + '\n'.join(e['text'] for e in mem) + '\n'.join((i.get('note') or '') + (i.get('title') or '') for i in items)
            r['notes'] = check_notes(notes_dir, {n for n in os.listdir(notes_dir) if n in refs}, now, th)
        report['bots'][name] = r
    shared_adv = []
    for n, s in shared.items():
        counts = [v['used'].get(n) for v in per_bot_skills.values()]
        total = None if all(c is None for c in counts) else sum(c or 0 for c in counts)
        shared_adv += skill_advice(n, s, total, now, th, '共享')
    report['cross_bot'] = check_skills(per_bot_skills, shared, th) + shared_adv + cross_rules(dev_rules, th) + memory_dups(mem_by_bot, th)

    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, 'workspace.json'), 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    with open(os.path.join(out_dir, 'workspace.md'), 'w', encoding='utf-8') as f:
        f.write(render(report))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(summary(report))
        print(f'\n明细：{os.path.join(out_dir, "workspace.md")}（只读体检，建议都要人工确认后再改）')


SECTIONS = (('instructions', 'instructions'), ('memory', 'memory'), ('notes', 'notes/（旧版）'), ('skills', 'skills/'), ('items', 'items'))


def count_advice(r):
    return sum(len(r[k]['advice']) for k, _ in SECTIONS if r.get(k))


def sink_count(r):
    return sum(1 for k in ('instructions', 'memory', 'skills') for a in r[k]['advice'] if '下沉' in a or '已有的条款' in a)


def summary(rep):
    lines = [f'workspace 体检：{len(rep["bots"])} 个 bot，共享技能 {len(rep["shared_skills"])} 个；'
             f'全局规则 {len(rep["rule_files"]["global"])} 份、项目规则 {sum(len(v) for v in rep["rule_files"]["projects"].values())} 份参与下沉比对']
    for name, r in rep['bots'].items():
        ins, me, it = r['instructions'], r['memory'], r['items']
        kinds = ins['kinds']
        mem = (f'memory {me["entries"]} 条/索引 {me["index_bytes"]}/{me["index_limit"]}B（{me["ratio"]:.0%}）' if me['layout'] == 'files'
               else f'memory（旧版表）{me["bytes"]}/{me["limit"]}B（{me["ratio"]:.0%}）')
        lines.append(f'- {name}：instructions {ins["rules"]} 条/{ins["chars"]} 字符（调度 {kinds.get("butler", 0)}、研发规范 {kinds.get("dev", 0)}、'
                     f'混合 {kinds.get("mixed", 0)}）；{mem}；私有技能 {len(r["skills"]["own"])} 个；'
                     f'事项 open {it["open"]}、waiting {it["waiting"]}；建议 {count_advice(r)} 条（其中下沉 {sink_count(r)} 条）')
    if rep['cross_bot']:
        lines.append(f'- 跨 bot / 共享技能：建议 {len(rep["cross_bot"])} 条')
    return '\n'.join(lines)


def render(rep):
    out = ['# bot workspace 体检', '', f'生成于 {rep["generated_at"]}。只读检查，下面的「建议」都要人工确认后再改；'
           'Instructions 改动走 apply.py（新版直接生效，没有审批卡片，所以只发用户确认过的）；下沉到全局 / 项目规则的由复盘会话改规则文件后再删 bot 里那份；'
           'memory / skills / items 让 bot 自己改（memory 由它的 memory 线程维护）或由用户手动处理。', '',
           summary(rep), '', '下沉比对用的规则文件：']
    out += [f'- 全局：{p}' for p in rep['rule_files']['global']] or ['- 全局：（没找到）']
    out += [f'- 项目 {t}：{", ".join(fs)}' for t, fs in rep['rule_files']['projects'].items()]
    out.append('')
    for name, r in rep['bots'].items():
        out += [f'## {name}', '']
        if r.get('main_project'):
            out += [f'子线程主要在项目 {r["main_project"]}。', '']
        for key, title in SECTIONS:
            sec = r.get(key)
            if not sec:
                continue
            facts = {k: v for k, v in sec.items() if k not in ('advice', 'own')}
            out += [f'### {title}', '', '- 现状：' + '，'.join(f'{k}={v}' for k, v in facts.items())]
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
