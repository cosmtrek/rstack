"""技能盘点：本机装了哪些技能、窗口内各被多少个会话用过、怎么触发的，给出清除 / 改描述 / 简化 / 合并的候选。

scan.py 按文件路径加载本模块（`python3 -I` 下同目录模块不在 sys.path 里）。口径：
- 清单：各宿主的个人技能目录、Claude 插件和同步技能、本期覆盖到的仓库里的 `.claude/skills` 与 `.agents/skills`，
  再加配置 `skill_dirs`。只统计清单里的名字；清单外出现的名字（内置技能、已删除的、路径误匹配）单列在 `unlisted`。
- 用过 = 会话里调用 Skill 工具、读过 SKILL.md 或跑过技能的 scripts/。按会话计数，同一会话多次只算一次。
- 手动 = 触发前最近一条用户消息里点名了技能（`/name`、`$name` 或直接写名字）；否则算自动。三个宿主口径一致。
- 误触发信号 = 自动加载后的下一条用户消息被预标成「纠正?」。
- 合并信号 = 常在同一会话里一起出现，或描述高度相似。
- 历史 = `$AGENT_RETRO_DIR/metrics.jsonl` 里往期的 `skills.used`（旧版只有 `skill_usage`，出现过就算用过）。
候选只是提示，进确认表前要看描述、正文和会话原文。仓库级技能只提建议。
"""
import collections, datetime as dt, fnmatch, glob, itertools, json, os, re

ALIASES = {'weekly-retro': 'agent-retro', 'claude-lead': 'agent-lead'}  # 改名前后合并；环境里的其它改名写配置 skill_aliases
DEFAULT_EXCLUDE_REPO_GLOBS = ('*/scratch/*', '*/tmp/*')  # 默认跳过临时/研究克隆仓；配置 exclude_skill_repo_globs 可覆写（传 [] 可关闭）
IDLE_DAYS = 28        # 连续这么久没人用、且装了这么久的，列为清除候选
EXPLICIT_SHARE = 0.8  # 手动占比高：描述没让模型认出来
MISFIRE_SHARE = 0.3   # 自动加载后马上被纠正的比例高：描述太宽
CO_SESSIONS, CO_SHARE = 3, 0.6
DESC_SIM, CO_DESC_SIM = 0.35, 0.15
LONG_DESC, LONG_DESC_MAX_SESSIONS = 400, 2  # 描述每轮都在上下文里，长而少用的是常驻成本


def _frontmatter(path):
    try:
        text = open(path, encoding='utf-8', errors='ignore').read()
    except OSError:
        return {}, 0
    meta = {}
    m = re.match(r'---\n(.*?)\n---\n', text, re.S)
    if m:
        key = None
        for line in m.group(1).splitlines():
            if line.startswith((' ', '\t')):  # 多行值（`>` / `|` 或缩进续行）
                if key: meta[key] = (meta[key] + ' ' + line.strip()).strip()
                continue
            k, _, v = line.partition(':')
            key = k.strip() if _ else None
            if key: meta[key] = '' if v.strip() in ('>', '|', '>-', '|-') else v.strip().strip('"\'')
    return meta, text.count('\n') + 1


def _main_repo(root):
    """worktree 的 .git 是文件（gitdir: <主仓库>/.git/worktrees/x），归回主仓库，避免同一仓库的技能按 worktree 重复。"""
    g = os.path.join(root, '.git')
    if os.path.isfile(g):
        try:
            m = re.match(r'gitdir:\s*(.+?)/\.git/worktrees/', open(g).read())
            if m: return m.group(1)
        except OSError: pass
    return root


def exclude_repo_globs(cfg):
    """解析并校验 exclude_skill_repo_globs（缺省用默认列表，显式 [] 关闭）；类型无效时返回 None。"""
    if 'exclude_skill_repo_globs' not in cfg or cfg['exclude_skill_repo_globs'] is None:
        return list(DEFAULT_EXCLUDE_REPO_GLOBS)
    raw = cfg['exclude_skill_repo_globs']
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list) and all(isinstance(x, str) for x in raw):
        return list(raw)
    return None


def _is_excluded_repo(root, globs):
    real = os.path.realpath(root)
    home = os.path.expanduser('~')
    tilde = real.replace(home, '~', 1) if real.startswith(home + os.sep) else real
    for pat in globs:
        exp = os.path.expanduser(pat)
        if fnmatch.fnmatch(real, exp) or fnmatch.fnmatch(tilde, pat) or fnmatch.fnmatch(real + '/', exp):
            return True
    return False


def inventory(cfg, roots):
    """返回 {名字: 信息}。roots 是本期覆盖到的仓库 / worktree 根目录（真实路径）。"""
    home = os.path.expanduser
    inv = {}

    def add(name, path, host, scope, repo=None):
        meta, lines = _frontmatter(path)
        e = inv.setdefault(name, {'hosts': set(), 'scope': scope, 'repos': set(), 'path': path,
                                  'plugin': name.split(':')[0] if ':' in name else None,
                                  'description': meta.get('description', ''), 'lines': lines,
                                  'mtime': os.path.getmtime(path)})
        e['hosts'].add(host)
        if repo: e['repos'].add(repo.replace(home('~'), '~'))
        e['mtime'] = min(e['mtime'], os.path.getmtime(path))

    def scan_dir(d, host, scope='personal', prefix='', repo=None):
        for p in sorted(glob.glob(os.path.join(glob.escape(d), '*', 'SKILL.md'))):
            n = os.path.basename(os.path.dirname(p))
            if not n.startswith('.'): add(prefix + n, p, host, scope, repo)

    claude = home(os.environ.get('CLAUDE_CONFIG_DIR') or '~/.claude')
    codex = home(os.environ.get('CODEX_HOME') or '~/.codex')
    scan_dir(os.path.join(claude, 'skills'), 'claude')
    for d in glob.glob(os.path.join(glob.escape(claude), 'skills', 'synced', '*')):
        if not os.path.basename(d).startswith('.'): scan_dir(d, 'claude', 'synced', 'anthropic-skills:')
    try:
        plugins = json.load(open(os.path.join(claude, 'plugins', 'installed_plugins.json'))).get('plugins') or {}
    except (OSError, ValueError):
        plugins = {}
    for key, installs in plugins.items():
        for i in installs or []:
            if i.get('installPath'): scan_dir(os.path.join(i['installPath'], 'skills'), 'claude', 'plugin', key.split('@')[0] + ':')
    scan_dir(os.path.join(codex, 'skills'), 'codex')
    codex_cfg = ''
    try:
        codex_cfg = open(os.path.join(codex, 'config.toml'), encoding='utf-8', errors='ignore').read()
    except OSError:
        pass
    for d in glob.glob(os.path.join(glob.escape(codex), 'plugins', 'cache', '*', '*')):  # <市场>/<插件>/<版本>，取最新版本
        market = os.path.basename(os.path.dirname(d))
        plugin_name = os.path.basename(d)
        vers = sorted(glob.glob(os.path.join(glob.escape(d), '*', 'skills')), key=os.path.getmtime)
        if not vers: continue
        # 远端推荐市场缓存（如 *-remote）默认并未在 config.toml 显式启用，标为 remote-plugin 以免把未启用的缓存刷屏报成停用候选
        explicit_enabled = (f'{plugin_name}@{market}' in codex_cfg) or (f'"{plugin_name}"' in codex_cfg)
        scope = 'remote-plugin' if ('remote' in market and not explicit_enabled) else 'plugin'
        scan_dir(vers[-1], 'codex', scope, plugin_name + ':')
    for d in [os.path.join(os.environ.get('GEMINI_HOME') or '~/.gemini', 'antigravity-cli', 'builtin', 'skills'),
              '~/.t3/userdata/providers/antigravity/*/antigravity-acp/builtin/skills']:
        for g in glob.glob(home(d)): scan_dir(g, 'agy', 'builtin')
    scan_dir(home(os.path.join(os.environ.get('GEMINI_HOME') or '~/.gemini', 'config', 'skills')), 'agy')
    scan_dir(home('~/.agents/skills'), 'agents')
    extra = cfg.get('skill_dirs') or []
    for d in [extra] if isinstance(extra, str) else extra:
        for g in glob.glob(home(d)): scan_dir(g, 'config')
    globs = exclude_repo_globs(cfg)
    if globs is None: globs = list(DEFAULT_EXCLUDE_REPO_GLOBS)
    excluded_names = set()
    for root in roots:
        if os.path.realpath(root) == os.path.realpath(home('~')): continue  # 家目录下的技能目录已按个人技能计过
        repo = _main_repo(root)
        if _is_excluded_repo(root, globs) or _is_excluded_repo(repo, globs):
            for sub in ('.claude/skills', '.agents/skills'):
                for p in glob.glob(os.path.join(glob.escape(os.path.join(root, sub)), '*', 'SKILL.md')):
                    n = os.path.basename(os.path.dirname(p))
                    if not n.startswith('.'): excluded_names.add(n)
            continue
        for sub in ('.claude/skills', '.agents/skills'):
            scan_dir(os.path.join(root, sub), 'repo', 'repo', repo=repo)
    return inv, excluded_names


class SkillStats:
    def __init__(self, cfg):
        self.alias = {**ALIASES, **(cfg.get('skill_aliases') or {})}
        self.uses = collections.defaultdict(dict)  # 名字 -> {会话: {'ts', 'how', 'explicit'}}
        self.last_user = {}                       # 会话 -> 最近一条用户消息（小写）
        self.pending = collections.defaultdict(set)  # 会话 -> 上一条用户消息之后自动加载的技能
        self.corrected = collections.Counter()

    def use(self, name, src, ts, how):
        name = self.alias.get(name, name)
        last = self.last_user.get(src, '')
        short = name.split(':')[-1]
        explicit = bool(re.search(r'(?<![\w-])' + re.escape(name.lower()) + r'(?![\w-])', last)
                        or re.search(r'(?<![\w-])[/$]' + re.escape(short.lower()) + r'(?![\w-])', last))
        e = self.uses[name].get(src)
        if e is None:
            self.uses[name][src] = {'ts': ts or 0, 'how': {how}, 'explicit': explicit}
            if not explicit: self.pending[src].add(name)
        else:
            e['how'].add(how); e['explicit'] = e['explicit'] or explicit

    def user(self, src, text, tag):
        if tag == '纠正?':
            for n in self.pending.get(src, ()): self.corrected[n] += 1
        self.pending.pop(src, None)
        self.last_user[src] = text.lower()[:2000]

    def report(self, cfg, roots, since, until, history):
        inv, excluded_names = inventory(cfg, roots); now = dt.datetime.now().timestamp()
        # 路径里取到的是目录名，插件 / 同步技能在清单里带前缀；唯一对应时归过去（但被排除临时仓的同名技能不回退归入插件）
        by_short = collections.defaultdict(list)
        for n in inv: by_short[n.split(':')[-1]].append(n)
        def _resolve(n):
            if n in inv: return n
            if n in excluded_names: return n
            return by_short[n][0] if len(by_short.get(n, [])) == 1 else n
        uses = collections.defaultdict(dict)
        for n, sess in self.uses.items():
            target = _resolve(n)
            for s, e in sess.items():
                cur = uses[target].get(s)
                if cur is None or e['ts'] < cur['ts']: uses[target][s] = {**e, 'how': set(e['how']) | (cur or {}).get('how', set())}
        self.corrected = collections.Counter({_resolve(n): c for n, c in self.corrected.items()})

        last_seen, span_start = {}, since
        for h in history:
            span_start = min(span_start, h['since'])
            for n in h['used']:
                n = self.alias.get(n, n); last_seen[n] = max(last_seen.get(n, 0), h['until'])
        week = lambda ts: '%d-W%02d' % dt.datetime.fromtimestamp(ts).isocalendar()[:2]

        used, rows = {}, []
        for n in sorted(set(inv) | set(uses)):
            sess = uses.get(n, {})
            auto = sum(not e['explicit'] for e in sess.values())
            rec = {'sessions': len(sess),
                   'by_host': dict(collections.Counter(s[:2] for s in sess)),
                   'explicit': len(sess) - auto, 'auto': auto,
                   'corrected_after_auto': self.corrected.get(n, 0),
                   'script_only': sum(e['how'] == {'script'} for e in sess.values()),
                   'weekly': dict(sorted(collections.Counter(week(e['ts']) for e in sess.values() if e['ts']).items()))}
            if sess:
                rec['last'] = dt.datetime.fromtimestamp(max(e['ts'] for e in sess.values())).strftime('%Y-%m-%d')
                used[n] = rec['last']
            if n in inv:
                i = inv[n]
                rec.update(scope=i['scope'], hosts=sorted(i['hosts']), lines=i['lines'], desc_chars=len(i['description']),
                           path=i['path'].replace(os.path.expanduser('~'), '~'))
                if i['plugin']: rec['plugin'] = i['plugin']
                if i['repos']: rec['repos'] = sorted(i['repos'])
                seen = max(e['ts'] for e in sess.values()) if sess else last_seen.get(n)
                rec['idle_days'] = round((until - seen) / 86400) if seen else None
                rec['age_days'] = round((now - i['mtime']) / 86400)  # 距 SKILL.md 最后修改；刚改过的说明还有人在维护，不列清除
            rows.append((n, rec))

        listed = {n: r for n, r in rows if n in inv}
        unlisted = {n: r['sessions'] for n, r in rows if n not in inv and r['sessions']}
        # 共现：同一会话里都用过的技能对
        per_sess = collections.defaultdict(set)
        for n in listed:
            for s in uses.get(n, {}): per_sess[s].add(n)
        co = collections.Counter(p for ns in per_sess.values() for p in itertools.combinations(sorted(ns), 2))
        sims = []
        for a, b in itertools.combinations(sorted(listed), 2):
            if 'builtin' in (inv[a]['scope'], inv[b]['scope']) or (inv[a]['plugin'] and inv[a]['plugin'] == inv[b]['plugin']):
                continue  # 内置的改不了，同一插件内的相似是插件作者的事
            x = _sim(inv[a]['description'], inv[b]['description'])
            if x >= DESC_SIM: sims.append((a, b, round(x, 2)))

        span_days = (until - span_start) / 86400
        idle = lambda r: (r['idle_days'] is None and span_days >= IDLE_DAYS) or (r['idle_days'] or 0) >= IDLE_DAYS
        cand = []
        # 插件 / 同步技能不能单个删：整个插件都没人用才提停用；内置技能不提
        plugins = collections.defaultdict(list)
        for n, r in listed.items():
            if r['scope'] in ('plugin', 'synced'): plugins[r['plugin'] or n].append((n, r))
        for pl, items in sorted(plugins.items()):
            if not any(r['sessions'] for _, r in items) and all(idle(r) for _, r in items):
                cand.append({'skill': pl, 'action': '停用插件', 'why': f'{len(items)} 个技能，有记录的 {span_days:.0f} 天里都没用过（先确认宿主里确实启用着）'})
        for n, r in listed.items():
            if r['scope'] not in ('personal', 'repo'): continue
            note = '（仓库级，只提建议）' if r['scope'] == 'repo' else ''
            if not r['sessions'] and r['age_days'] >= IDLE_DAYS and idle(r):
                why = f'{r["idle_days"]} 天没用过' if r['idle_days'] is not None else f'有记录的 {span_days:.0f} 天里从没用过'
                cand.append({'skill': n, 'action': '清除', 'why': why + note})
            if r['sessions'] >= 3 and r['explicit'] / r['sessions'] >= EXPLICIT_SHARE:
                cand.append({'skill': n, 'action': '改描述', 'why': f'{r["sessions"]} 个会话里 {r["explicit"]} 个是点名触发，模型没按描述自己认出来{note}'})
            if r['auto'] >= 3 and r['corrected_after_auto'] / r['auto'] >= MISFIRE_SHARE:
                cand.append({'skill': n, 'action': '收窄描述', 'why': f'自动加载 {r["auto"]} 次，其中 {r["corrected_after_auto"]} 次下一条用户消息就是纠正{note}'})
            if r['desc_chars'] >= LONG_DESC and r['sessions'] <= LONG_DESC_MAX_SESSIONS:
                cand.append({'skill': n, 'action': '缩短描述', 'why': f'描述 {r["desc_chars"]} 字常驻上下文，本期只用了 {r["sessions"]} 个会话{note}'})
        # 合并要两头都对上：描述相似；或经常一起用且描述有一定重叠（只是一起用多半是上下游，不是重复）
        simd = {(a, b): x for a, b, x in sims}
        for (a, b), c in co.most_common():
            if 'builtin' in (inv[a]['scope'], inv[b]['scope']) or (inv[a]['plugin'] and inv[a]['plugin'] == inv[b]['plugin']): continue
            x = _sim(inv[a]['description'], inv[b]['description'])
            if c >= CO_SESSIONS and c / min(listed[a]['sessions'], listed[b]['sessions']) >= CO_SHARE and x >= CO_DESC_SIM and (a, b) not in simd:
                cand.append({'skill': f'{a} + {b}', 'action': '合并?', 'why': f'{c} 个会话一起出现（各 {listed[a]["sessions"]} / {listed[b]["sessions"]}），描述相似度 {x:.2f}'})
        for a, b, x in sims:
            c = co.get((a, b), 0)
            cand.append({'skill': f'{a} + {b}', 'action': '合并?', 'why': f'描述相似度 {x}，一起出现 {c} 个会话'})

        return {'installed': len(listed), 'used': sum(1 for r in listed.values() if r['sessions']),
                'history_days': round(span_days),
                'by_skill': dict(sorted(listed.items(), key=lambda kv: (-kv[1]['sessions'], kv[0]))),
                'unlisted': dict(sorted(unlisted.items(), key=lambda kv: -kv[1])),
                'co_used': [[a, b, c] for (a, b), c in co.most_common(10)],
                'similar_descriptions': sorted(sims, key=lambda t: -t[2])[:10],
                'candidates': cand, 'used_last': used}


def _grams(s):
    s = re.sub(r'`[^`]*`|[/$][\w:-]+', ' ', s.lower())
    toks = re.findall(r'[a-z][a-z0-9-]{2,}', s)
    cjk = re.findall(r'[一-鿿]+', s)
    return set(toks) | {w[i:i + 2] for w in cjk for i in range(len(w) - 1)}


def _sim(a, b):
    ga, gb = _grams(a), _grams(b)
    return len(ga & gb) / len(ga | gb) if ga and gb else 0.0


def history(path, before):
    """往期 metrics.jsonl 里 until 早于本期的记录：[{since, until, used}]，used 是用过的技能名。"""
    out = []
    try:
        lines = open(path, encoding='utf-8').read().splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            d = json.loads(line)
            s = dt.datetime.fromisoformat(d['since']).timestamp(); u = dt.datetime.fromisoformat(d['until']).timestamp()
        except (ValueError, KeyError, TypeError):
            continue
        if u > before: continue
        used = list(((d.get('skills') or {}).get('used_last') or {}).keys()) or list((d.get('skill_usage') or {}).keys())
        out.append({'since': s, 'until': u, 'used': used})
    return out
