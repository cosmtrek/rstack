#!/usr/bin/env python3
"""只读扫描一段时间内的 Claude Code、Codex 与 Antigravity（agy）会话记录，产出复盘用的指标和样本。

用法: python3 -I scan.py --since 2026-11-02 [--until 2026-11-09] [--out <目录>] [--include-retro]
产物:
  <out>/metrics.json  固定指标，用于跨周对比（含每千次工具调用的比率 rates，窗口长短不同时比这个）；flows 是高频高成本流程
  <out>/samples.md    每类样本，按会话轮流取，避免被单个会话占满
  <out>/turns.tsv     窗口内所有短的用户消息（时间 / 来源 / 会话 / 标签 / 原文），介入判读以它为准
指标口径改动要同步改 METRICS_VERSION 并写进 tune-log，否则跨周对比失真。
环境相关的配置（常用 CLI、速查技能、流程领域表、反复出现的 ID 形状、补充的介入说法）放在 $AGENT_RETRO_CONFIG，
默认 $RSTACK_HOME/config/agent-retro.json（私有，不进仓库），格式见 config.example.json；没有配置文件时用下面的通用默认值。
环境相关的正则和事例只写进私有配置；公开仓库里只改通用机制。
"""
import argparse, collections, datetime as dt, importlib.util, inspect, json, os, re, sys

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from lib.rstack_shared import paths, sessions


def _load(name, rel=None):
    base = os.path.dirname(os.path.realpath(__file__))
    p = os.path.join(base, *(rel or (name + '.py',)))
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); return mod
sk = _load('skill_stats')

METRICS_VERSION = 14
# v2: 按记录时间戳筛选、覆盖统计；v3: 用户消息分推进/介入，读 hook 命中日志
# v4: 默认排除复盘会话；介入正则只做预标注，另出 turns.tsv 供人工判读；新增空确认、技能使用、
#     help 会话是否加载过速查技能、报错细分、每千次工具调用比率；Codex 拦截只认明确的拒绝文本；样本按会话轮流取
# v5: 新增 flows（高频高成本流程）：不看成败，按「流程实例 × 平均步数」找每次都要很多步的同类操作，
#     附跨会话反复出现的 ID / 坐标、临时手写的 JWT/curl 包装脚本、各领域专用工具的采用率、耗时；
#     复盘会话不再整条排除，只丢掉发起复盘之后的记录；原有指标只受这一条影响
# v6: 兼容自定义会话目录和新版 Hook 日志，补计委派提醒，移除环境专用的流程排除项
# v7: 新增 Antigravity（agy）会话（ag: 前缀，排除 nesting_depth > 0 的子代理会话）；sessions 多一项 agy，
#     user_turns / tool_calls 等计数含 agy，跨期比较时看 rates，或减去 agy 部分再和 v6 比
# v8: 新增 skills（技能盘点）：对照本机技能清单按会话计数，分手动 / 自动、宿主、周，附共现、描述相似度和清除 / 合并候选；
#     skill_usage 口径不变（事件次数），Codex 的 apply_patch 不再算作用了技能
# v9: 新增 lead（agent-lead 委派效果与效率）：按任务聚合一次通过 / 手修 / 返工归因与契约缺口、按 Lead 模型对比、审查与方案评审采纳率、
#     执行摩擦与环境失败、三端主会话与派发 token 外移比例，以及累计只读 ≥60 且未派发的疑似漏派主会话
# v10: 修正 flows.help 误把 df/free/ls -h 计为 --help 的口径；排除跨线程转发前缀的介入误报；过滤 Codex 未启用远程插件缓存候选
# v11: 新增侦察与施工并行度、疑似错失并行线索及主会话同回合扇出指标
# v12: 收紧 SELF_CORR 与 USER_CORR 误报（排除报告正文中的「收回/自我更正」与用户自纠/宽泛「只需要」）；skill_stats 跳过 scratch/tmp 临时仓
# v13: 统一共享会话发现与过滤（纳入 Codex 归档与默认 T3 agy 路径，排除派发/exec/sdk-cli/子代理/T3 Bot 会话，主会话 token 应用 retro_cuts）
# v14: 移除正则介入和自纠 KPI；重复实体和速查技能加载字段仅在显式配置时输出。

def load_config():
    configured = os.environ.get('AGENT_RETRO_CONFIG')
    path = os.path.expanduser(configured) if configured else paths.config_dir() / 'agent-retro.json'
    if not os.path.exists(path):
        if configured: sys.exit(f'AGENT_RETRO_CONFIG 指定的配置文件不存在：{path}')
        return {}
    try:
        return paths.load_json_config(path, strict=True)
    except ValueError as e:
        sys.exit(f'读取扫描配置失败：{path}：{e}')


def extend(cfg, builtin, key, full=False):
    """内置正则 + 配置里补充的说法（字符串或字符串列表，按「或」合并）。full=True 时补充项要整句匹配。"""
    extra = cfg.get(key) or []
    extra = [extra] if isinstance(extra, str) else extra
    try:
        if not isinstance(extra, list) or not all(isinstance(x, str) for x in extra): raise TypeError('应为正则字符串或字符串列表')
        for x in extra: re.compile(x)
    except (TypeError, re.error) as e:
        sys.exit(f'扫描配置 {key} 无效：{e}')
    if not extra: return re.compile(builtin)
    tail = '|'.join(f'(?:^(?:{x})$)' if full else f'(?:{x})' for x in extra)
    return re.compile(f'(?:{builtin})|{tail}')

SELF_CORR = re.compile(r'[^。\n]*(更正一下|(?<!自)我更正|我(?:之前|刚才|上面)?(?:说错|看错|看反|弄错)|(?:是我|刚才)(?:说错|看错)|我看反了?|收回(?:我|刚才|上面|之前)|我上一条|我上次说|之前说的不对|不是我之前说的|我前面说过)[^。\n]*')
CL_DENY = re.compile(r'denied|auto mode classifier|not allowed|Blocked:|安全检查|safety check', re.I)
CX_DENY = re.compile(r'sandbox.{0,20}den|rejected by user|was not approved|blocked by policy', re.I)
AG_DENY = re.compile(r'permission check failed|denied by|Permission prompt|rejected by user|was not approved', re.I)
RETRO_RUN = re.compile(r"""(?:agent|weekly)-retro/scripts/(?:scan|replay)\.py(?:\\?['"])?\s+--""")
RETRO_CMD = re.compile(r'<command-name>/?(?:agent|weekly)-retro</command-name>')
SKILL_PATH = re.compile(r'skills/([\w-]+)/(SKILL\.md|scripts/[\w.-]+)')
SKIP_USER = ('<', '[Request', '[T3 Code: the agent in T3 thread', 'Base directory for this skill', 'This session is being continued', 'Delegated task', '# AGENTS.md', '# 方案评审任务', '# 审查任务', '# 任务 ', 'Context handoff', '[Historical')
# 跨线程/Bot 转述工单前缀：保留在 turns.tsv 供人工查阅，但跳过正则介入预标注，避免误报
RELAY_USER = re.compile(r'^(?:用户确认[：:]|用户想看|用户反馈|用户问[：:]|##\s*用户原话)')
# 命令里只有 --help，或非 human-readable 类命令后的独立 -h 才算查帮助（排除 df -h / free -h / ls -h 等）
NON_HELP_DASH_H = frozenset({'df', 'du', 'free', 'ls', 'sort', 'grep', 'rg', 'ps', 'head', 'tail', 'ss', 'netstat', 'curl'})

def _is_help_cmd(cmd):
    if '--help' in cmd:
        return True
    for seg in re.split(r'\|\||&&|;|\||\n', cmd):
        toks = seg.strip().split()
        while toks and (re.match(r'^\w+=', toks[0]) or toks[0] in ('sudo', 'exec', 'env', 'timeout')):
            toks.pop(0)
        if not toks:
            continue
        prog = os.path.basename(toks[0].strip('"\''))
        if prog not in NON_HELP_DASH_H and '-h' in toks[1:4]:
            return True
    return False

def parse_ts(d):
    return sessions.parse_iso_ts(d.get('timestamp'))

_ROOTS = {}
def repo_root(cwd):
    # 归到所在仓库 / worktree 根目录（含 .git 文件或目录）；不在仓库里就用原路径
    if cwd in _ROOTS: return _ROOTS[cwd]
    p = cwd
    while p and p != '/':
        if os.path.exists(os.path.join(p, '.git')): break
        p = os.path.dirname(p)
    _ROOTS[cwd] = r = (p if p and p != '/' else cwd).replace(os.path.expanduser('~'), '~')
    return r

def text_of(c):
    if isinstance(c, str): return c
    if isinstance(c, list):
        return ' '.join(x.get('text', '') for x in c if isinstance(x, dict))
    return ''

def err_kind(name, txt):
    if 'Blocked: sleep' in txt: return 'sleep_blocked'
    if 'removal safety check' in txt: return 'rm_safety'
    if 'InputValidationError' in txt or 'Invalid parameters' in txt: return 'bad_params'
    if 'CLI_PARSE_ERROR' in txt or 'unknown option' in txt: return 'cli_parse'
    if 'modified since read' in txt or 'has not been read' in txt or 'String to replace not found' in txt: return 'edit_stale'
    if 'Exit code 144' in txt or 'timed out' in txt: return 'killed_or_timeout'
    return 'bash_nonzero' if name == 'Bash' else 'other'


# ---- 高频高成本流程（v5）----
# 失败拐点和用户纠正看不到「没出错但每次都很费劲」的流程（例：拉群消息 → 排查 → 回复，每次 4~17 步）。
# 做法：会话按用户消息切成任务段；每条命令归成「领域」；同一会话里相邻任务段（隔 ≤3 段、<60 分钟）
# 都用到该领域就合并成一个流程实例；按 实例数 × 平均步数 排序。
# (匹配命令原文的正则, 领域, 该领域的专用工具正则或 None)。按顺序匹配；匹配不上的按「程序 子命令」自动成族，新模式也能冒出来。
# 默认只给几个通用示例，真正有用的领域表放 config.json 的 domains（见 config.example.json）。
DEFAULT_DOMAINS = [
    (r'\bgh\s+(?:pr|run|issue)\b', 'GitHub PR / CI', None),
    (r'\bkubectl\b', 'Kubernetes', None),
    (r'\bdocker\b', 'Docker', None),
    (r'\bcurl\b[^|;&\n]*(?:Authorization|Bearer)', '带鉴权调接口', None),
]
TRIVIAL = set('cat sed head tail grep rg ls echo jq wc find sort awk cut printf true sleep date xargs tee tr uniq diff stat realpath '
              'basename dirname test export set source cd pwd which command type mkdir cp mv rm touch chmod ln env timeout nl column '
              'readlink du ps kill sha256sum base64 for do done if then fi while else elif exit read local seq until func function'.split())

def cmd_family(cmd, env, domains, flow_skip):
    """命令 → (领域, 签名)。会话内记住 S=~/x/tool.py 这类变量再展开，否则 "$S send" 认不出来。"""
    for k, v in re.findall(r'(?:^|[\s;&(])([A-Z_][A-Z0-9_]*)=["\']?([~/][^\s"\';&)]+)', cmd): env[k] = v
    cmd = re.sub(r'"?\$\{?([A-Z_][A-Z0-9_]*)\}?"?', lambda m: env.get(m.group(1), m.group(0)), cmd)
    body = re.sub(r'<<\s*[\'"]?(\w+)[\'"]?.*?\n\1\b', ' ', cmd, flags=re.S)  # heredoc 内容不算命令
    for p, d, _ in domains:
        if re.search(p, body, re.M): return d, d + ' ' + _sig(body)
    s = _sig(body)
    if not s or flow_skip.match(s.split()[0]): return None, s
    return (s.split()[0] if s.split()[0].endswith(('.py', '.sh', '.js')) else ' '.join(s.split()[:2])), s  # 脚本按脚本名成族

def _sig(body):
    for seg in re.split(r'\|\||&&|;|\||\n|\$\(', body):
        toks = [t for t in re.split(r'\s+', seg.strip()) if t and t not in '(){}']
        while toks and (re.match(r'^\w+=', toks[0]) or toks[0] in ('sudo', 'exec', 'time', 'nohup', 'env', 'timeout') or toks[0].isdigit()): toks.pop(0)
        if not toks or os.path.basename(toks[0]) in TRIVIAL: continue
        prog, rest = os.path.basename(toks[0].strip('"\'')), toks[1:]
        if prog.startswith(('python', 'bash', 'sh', 'node')) and rest and not rest[0].startswith('-'):
            prog, rest = os.path.basename(rest[0].strip('"\'')), rest[1:]
        sub = [t for t in rest if re.match(r'^\+?[a-z][\w-]{1,30}$', t)][:2]
        return ' '.join([prog] + sub)
    return ''

class Flows:
    def __init__(self, cfg):
        self.eps = []; self.env = {}
        self.domains = [tuple(d) for d in cfg.get('domains', [])] or DEFAULT_DOMAINS
        # 不成族的通用构建 / 测试 / 运行命令；config.json 的 flow_skip 可补充（程序名正则）
        self.flow_skip = extend(cfg, r'^(?:git|go|gofmt|bun|npm|pnpm|node|npx|make|ci\.sh|vitest|pytest|python3?|cargo|tsc|eslint|dispatch\.sh|ledger\.py)$', 'flow_skip', full=True)
        # 跨会话反复手写的 ID / 坐标（群 id、环境名、资源 id……），每次都要重新查就说明缺一个入口。按你的环境改 entity_regex（要有一个捕获组）。
        entity_regex = cfg.get('entity_regex')
        self.entity = re.compile(entity_regex) if isinstance(entity_regex, str) and entity_regex.strip() else None
        # 临时手写的接口包装脚本：写了 .sh / .py 文件、内容里带鉴权头。多了说明缺一个统一的调用工具
        self.wrapper = re.compile(r'(?:cat|tee)\s*>\s*\S+\.(?:sh|py)\b[\s\S]{0,4000}?(?:' + (cfg.get('wrapper_regex') or r'Authorization:|Bearer |-Token:') + ')', re.I)
    def session(self, src): self.env = {}; self.src = src; self.cur = None
    def user(self, ts, text): self.eps.append({'src': self.src, 'ts': ts, 'user': text[:80].replace('\n', ' '), 'calls': []}); self.cur = self.eps[-1]
    def call(self, ts, cmd):
        if self.cur is None: self.user(ts, '(会话开头)')
        dom, sig = cmd_family(cmd, self.env, self.domains, self.flow_skip)
        self.cur['calls'].append((dom, sig, cmd, ts))
    def report(self, top=12):
        inst, last = collections.defaultdict(list), {}
        for i, e in enumerate(self.eps):
            for d, n in collections.Counter(c[0] for c in e['calls'] if c[0]).items():
                j = last.get(d); prev = self.eps[j] if j is not None else None
                if prev and prev['src'] == e['src'] and e['ts'] - prev['ts'] < 3600 and i - j <= 3: inst[d][-1].append((i, n))
                else: inst[d].append([(i, n)])
                last[d] = i
        mins = collections.Counter()  # 每次调用记到下一次调用为止的时间（含等待和思考），单次封顶 10 分钟
        for e in self.eps:
            for c, nx in zip(e['calls'], e['calls'][1:]):
                if c[0]: mins[c[0]] += min(nx[3] - c[3], 600) / 60
        tools = {d: t for _, d, t in self.domains if t}
        rows = []
        for d, fl in inst.items():
            steps = [sum(n for _, n in f) for f in fl]
            if len(fl) < 3: continue
            idx = [i for f in fl for i, _ in f]; calls = [c for i in idx for c in self.eps[i]['calls'] if c[0] == d]
            worst = max(fl, key=lambda f: sum(n for _, n in f))
            rows.append({'domain': d, 'instances': len(fl), 'sessions': len({self.eps[i]['src'] for i in idx}), 'steps': sum(steps),
                         'mean_steps': round(sum(steps) / len(fl), 1), 'max_steps': max(steps), 'score': sum(steps), 'minutes': round(mins[d]),
                         'tool_share': (round(sum(any(re.search(tools[d], c[2]) for i, _ in f for c in self.eps[i]['calls']) for f in fl) / len(fl), 2) if d in tools else None),
                         'help': sum(_is_help_cmd(c[2]) for c in calls),
                         'top_sigs': collections.Counter(c[1] for c in calls).most_common(4),
                         'example': {'src': self.eps[worst[0][0]]['src'], 'user': self.eps[worst[0][0]]['user'],
                                     'seq': [c[1][:50] for i, _ in worst for c in self.eps[i]['calls'] if c[0]][:15]}})
        rows.sort(key=lambda r: -r['score'])
        ents = collections.defaultdict(lambda: [set(), collections.Counter()])
        wrappers = collections.Counter()
        for e in self.eps:
            for d, sig, cmd, _ in e['calls']:
                if self.entity is not None:
                    for entity in set(self.entity.findall(cmd)):
                        ents[entity][0].add(e['src'])
                        ents[entity][1][d or sig.split(' ')[0]] += 1
                if self.wrapper.search(cmd): wrappers[e['src']] += 1
        report = {'top': rows[:top], 'adhoc_wrappers': {'scripts': sum(wrappers.values()), 'sessions': len(wrappers)}}
        if self.entity is not None:
            ent_rows = ([k, len(v[0]), sum(v[1].values()), v[1].most_common(2)]
                        for k, v in ents.items() if len(v[0]) >= 3)
            report['repeated_entities'] = sorted(ent_rows, key=lambda r: -r[1])[:12]
        return report

class Acc:
    def __init__(self, cfg):
        self.user_corr = extend(cfg, r'(不对|不是这样|(?<!说)错了|看错|搞错|写错|弄错|(?:你|上面|刚才)说错|看反|没理解|没太理解|不要写|不用写|别再|只想看|只解决|先停|停掉|不是我要的'
                               r'|为啥不是|为什么不是|不用找|不用管|不要用|应该是.{0,30}吧|你直接改|直接改|写死|需要你修复|不行么|你只需要|按照规范|不要干预|不要限制|尽量简短|等部署好|给个结论)', 'user_corr')
        self.user_obs = extend(cfg, r'(卡在哪|为啥这么慢|为什么这么慢|怎么这么慢|现在什么情况|现在是什么情况|在跑.{0,6}么|还在跑|跑完了?么|推送了么|怎么还没'
                              r'|进展现在是啥|是不是结束了|有啥异常么|改了么|是不是.{0,8}过期|这个是改哪个|进展怎么样|进度怎么样)', 'user_obs')
        # 空确认：agent 停下来问、用户只回一句同意，没有新信息。多了说明 agent 在不必要的地方停
        self.empty_ok = extend(cfg, r'^(好的?|行|可以的?|嗯)?[，, ]*(那就?)?(提交|推送|推|修|改|加上|开干|开搞|继续|绑定|精简|删掉|修一下|改下|修复下|全部确认|按照你的建议来|接着干)?'
                              r'(一下)?(吧|下吧)?[。！ ]*$', 'empty_ok', full=True)
        # 统计 `<cli> <子命令> --help` 的 CLI 列表，可按速查技能覆盖范围配置。
        help_clis = cfg.get('help_clis') or ['gh', 'kubectl', 'docker', 'aws', 'gcloud']
        self.help_pattern = re.compile(r'((?:' + '|'.join(map(re.escape, help_clis)) + r')\s+[\w+.-]+(?:\s+[\w+.-]+)?)\s+(?:--help|-h\b)')
        cheatsheet = cfg.get('cheatsheet_skill')
        self.cheatsheet = cheatsheet.strip() if isinstance(cheatsheet, str) else ''
        self.B = collections.defaultdict(lambda: {'count': 0, 'samples': collections.defaultdict(list)})
        self.M = collections.Counter(); self.C = collections.defaultdict(lambda: {'sessions': set(), 'branches': set()})
        self.turns = []; self.skills = collections.Counter(); self.errk = collections.Counter()
        self.help_cmd = collections.Counter(); self.help_sess = set(); self.sheet_sess = set(); self.excluded = []; self.F = Flows(cfg)
        self.S = sk.SkillStats(cfg); self.roots = set()
    def add(self, key, sample, src):
        self.B[key]['count'] += 1
        s = self.B[key]['samples'][src]
        if len(s) < 6: s.append(sample[:220].replace('\n', ' '))
    def cover(self, cwd, branch, sid):
        if not cwd: return
        k = repo_root(cwd); self.C[k]['sessions'].add(sid); self.roots.add(os.path.expanduser(k))
        if branch: self.C[k]['branches'].add(branch)
    def user(self, ts, kind, src, text):
        # 介入 = 纠正 agent 或追问进度 / 卡顿；拍板、补需求、改范围算推进。正则只是预标注，判读看 turns.tsv
        self.M['user_turns'] += 1
        t = text.strip()
        self.S.user(src, t)
        if len(t) > 300: return
        tag = ''
        if not RELAY_USER.match(t):
            if self.empty_ok.match(t): tag = '空确认'
            elif self.user_corr.search(t): tag = '纠正?'
            elif self.user_obs.search(t): tag = '追问?'
        self.turns.append((ts, kind, src, tag, t.replace('\t', ' ').replace('\n', ' ⏎ ')))
    def skill(self, name, src, ts=None, how='load'):
        self.skills[name] += 1; self.S.use(name, src, ts, how)
        if self.cheatsheet and name == self.cheatsheet: self.sheet_sess.add(src)
    def helps(self, cmd, src, ts=None, skills=True):
        for h in self.help_pattern.findall(cmd):
            self.add('help_lookup', h, src); self.help_cmd[h] += 1; self.help_sess.add(src)
        if skills:
            for m in SKILL_PATH.finditer(cmd): self.skill(m.group(1), src, ts, 'load' if m.group(2) == 'SKILL.md' else 'script')

def retro_start(path):
    """复盘会话 = 用户用 /agent-retro（改名前叫 /weekly-retro）发起，或会话里真的执行过扫描 / 回放脚本。返回第一次发起的时间戳，
    之后的记录不计（它们引用的例子会被重复计数），之前的正常开发照常统计。只读过、改过技能文件的会话不算。"""
    try:
        with open(path, encoding='utf-8', errors='ignore') as transcript:
            for line in transcript:
                if 'agent-retro' not in line and 'weekly-retro' not in line: continue
                try: d = json.loads(line)
                except Exception: continue
                if not isinstance(d, dict) or sessions.claude_is_non_interactive(d): continue
                p = d.get('payload') or {}; c = (d.get('message') or {}).get('content') or p.get('content'); hit = False
                if d.get('type') == 'user' or p.get('role') == 'user':
                    hit = bool(RETRO_CMD.search(text_of(c)[:2000]))
                if p.get('type') in ('function_call', 'custom_tool_call', 'local_shell_call') and RETRO_RUN.search(json.dumps(p)): hit = True
                for b in c if isinstance(c, list) else []:
                    if isinstance(b, dict) and b.get('type') == 'tool_use' and RETRO_RUN.search(str((b.get('input') or {}).get('command', ''))): hit = True
                if hit: return parse_ts(d) or 0
    except OSError: pass
    return None

def agy_retro_start(path):
    """agy 版的 retro_start：用户以 /agent-retro 开头发起，或 run_command 执行过扫描 / 回放脚本。"""
    try:
        for kind, x, a, b in sessions.agy_steps(path):
            if (kind == 'user' and re.match(r'/?(?:agent|weekly)-retro\b', a.strip())) or \
               (kind == 'call' and RETRO_RUN.search(sessions.agy_command(a, b) or '')): return x or 0
    except OSError: pass
    return None

def claude_is_automated(path, delegated):
    if ('claude', path.stem) in delegated:
        return True
    with path.open(encoding='utf-8', errors='replace') as transcript:
        for line in transcript:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict) or record.get('isSidechain'):
                continue
            sid = record.get('sessionId')
            if sessions.is_bot_cwd(record.get('cwd')) or (isinstance(sid, str) and ('claude', sid) in delegated):
                return True
            if sessions.claude_is_non_interactive(record):
                return True
    return False

def scan_claude(files, A, W0):
    for f, cut in files:
        W = (W0[0], min(W0[1], cut))
        src = 'cl:' + os.path.basename(f)[:8]; names = {}; A.F.session(src)
        with open(f, encoding='utf-8', errors='ignore') as transcript:
            for line in transcript:
                try: d = json.loads(line)
                except Exception: continue
                x = parse_ts(d)
                if x is None or not (W[0] <= x < W[1]) or sessions.claude_is_non_interactive(d): continue
                A.cover(d.get('cwd'), d.get('gitBranch'), src)
                c = (d.get('message') or {}).get('content'); role = d.get('type')
                if role == 'user' and isinstance(c, str) and not d.get('isMeta'):
                    if not c.startswith(SKIP_USER): A.user(x, 'claude', src, c); A.F.user(x, c)
                if not isinstance(c, list): continue
                for b in c:
                    if not isinstance(b, dict): continue
                    t = b.get('type')
                    if t == 'tool_use':
                        names[b.get('id')] = b.get('name'); A.M['tool_calls'] += 1; i = b.get('input') or {}
                        if b.get('name') == 'Skill' and i.get('skill'): A.skill(i['skill'], src, x)
                        elif b.get('name') == 'Read':
                            m = SKILL_PATH.search(str(i.get('file_path')))
                            if m: A.skill(m.group(1), src, x)
                        elif b.get('name') == 'Bash': A.helps(i.get('command', ''), src, x); A.F.call(x, i.get('command', ''))
                    elif t == 'tool_result' and b.get('is_error'):
                        txt = text_of(b.get('content')).replace('\n', ' '); n = names.get(b.get('tool_use_id'), '?')
                        k = err_kind(n, txt); A.errk[k] += 1
                        A.add('denied' if (k in ('sleep_blocked', 'rm_safety') or CL_DENY.search(txt[:300])) else 'tool_error', f"[{n}] {txt}", src)
                    elif t == 'text' and role == 'assistant':
                        for m in SELF_CORR.finditer(b.get('text', '')): A.add('self_correction', m.group(0), src)
                    elif t == 'text' and role == 'user' and not d.get('isMeta'):
                        s = b.get('text', '')
                        if s and not s.startswith(SKIP_USER): A.user(x, 'claude', src, s); A.F.user(x, s)

def scan_codex(files, A, W0):
    for f, cut in files:
        W = (W0[0], min(W0[1], cut))
        src = 'cx:' + os.path.basename(f)[-18:-6]; cwd = None; A.F.session(src)
        with open(f, encoding='utf-8', errors='ignore') as transcript:
            for line in transcript:
                try: d = json.loads(line)
                except Exception: continue
                p = d.get('payload') or {}
                if d.get('type') in ('session_meta', 'turn_context'): cwd = p.get('cwd') or cwd
                x = parse_ts(d)
                if x is None or not (W[0] <= x < W[1]): continue
                A.cover(cwd, None, src)
                if d.get('type') != 'response_item': continue
                pt = p.get('type')
                if pt == 'message':
                    txt = text_of(p.get('content'))
                    if p.get('role') == 'user' and txt and not txt.startswith(SKIP_USER): A.user(x, 'codex', src, txt); A.F.user(x, txt)
                    elif p.get('role') == 'assistant':
                        for m in SELF_CORR.finditer(txt): A.add('self_correction', m.group(0), src)
                elif pt in ('function_call', 'custom_tool_call', 'local_shell_call'):
                    # apply_patch 是在改技能文件，不算用了技能
                    A.M['tool_calls'] += 1; A.helps(json.dumps(p, ensure_ascii=False), src, x, skills=p.get('name') != 'apply_patch')
                    for cm in codex_cmds(p): A.F.call(x, cm)
                elif pt in ('function_call_output', 'custom_tool_call_output'):
                    out = json.dumps(p.get('output', ''), ensure_ascii=False)
                    if CX_DENY.search(out[:600]): A.add('denied', out.replace('\\n', ' '), src)

def scan_agy(convs, A, W0):
    """convs: (transcript 路径, conversationId, 元数据, 截止时间)。子代理会话在收集时已排除。"""
    for f, cid, meta, cut in convs:
        W = (W0[0], min(W0[1], cut))
        src = 'ag:' + cid[:8]; A.F.session(src)
        cwd = meta.workspaces[0] if meta and meta.workspaces else None
        for kind, x, a, b in sessions.agy_steps(f):
            if x is None or not (W[0] <= x < W[1]): continue
            if kind == 'call' and not cwd and isinstance(b.get('Cwd'), str): cwd = b['Cwd']
            A.cover(cwd or '(agy 未知工作区)', None, src)  # 没有 db 也没有 Cwd 时仍要计入会话数
            if kind == 'user':
                if a and not a.startswith(SKIP_USER): A.user(x, 'agy', src, a); A.F.user(x, a)
            elif kind == 'text':
                for m in SELF_CORR.finditer(a): A.add('self_correction', m.group(0), src)
            elif kind == 'call':
                A.M['tool_calls'] += 1
                cmd = sessions.agy_command(a, b)
                if cmd is not None: A.helps(cmd, src, x); A.F.call(x, cmd)
                m = SKILL_PATH.search(sessions.agy_file_path(b) or '')
                if m: A.skill(m.group(1), src, x)
            elif kind == 'result':
                txt = sessions.agy_result_error(a, b)
                if txt is None: continue
                txt = txt.replace('\n', ' '); n = (b or {}).get('name') or a.get('type') or '?'
                k = err_kind('Bash' if n == 'run_command' else n, txt); A.errk[k] += 1
                A.add('denied' if (k in ('sleep_blocked', 'rm_safety') or AG_DENY.search(txt[:300])) else 'tool_error', f"[{n}] {txt}", src)

def codex_cmds(p):
    # Codex 的 exec 是一段 JS，里面可能有多次 tools.exec_command({cmd: "..."})；function_call 的参数是 JSON
    raw = p.get('input') or p.get('arguments') or ''
    out = []
    for m in re.finditer(r'\b(?:cmd|command)"?\s*:\s*("(?:[^"\\]|\\.)*")', raw):
        try: out.append(json.loads(m.group(1)))
        except ValueError: pass
    return out

def hook_hits(W):
    path = paths.state_dir() / 'hooks' / 'hits.jsonl'; out = collections.Counter()
    if not os.path.exists(path): return {}
    for line in open(path):
        try:
            d = json.loads(line)
            stamp = re.sub(r'([+-]\d{2})(\d{2})$', r'\1:\2', d['ts'])
            x = dt.datetime.fromisoformat(stamp).timestamp()
        except Exception: continue
        if not (W[0] <= x < W[1]): continue
        kind = 'selftest' if d.get('selftest') or 'retro-selftest' in (d.get('command') or '') else d.get('decision')
        out[f"{d.get('rule')}:{kind}"] += 1
    return dict(out)

def spread(samples, n=20):
    # 按会话轮流取样本，单个会话不会占满
    out, pools = [], [(src, list(v)) for src, v in samples.items()]
    while pools and len(out) < n:
        for src, v in list(pools):
            if v and len(out) < n: out.append(f"{v.pop(0)}  〔{src}〕")
            if not v: pools.remove((src, v))
    return out

TOOL_METRICS = ('help_lookup', 'denied', 'tool_error')

def write_parallelism(w, parallelism, fanout):
    w.write('\n### 派发轮次并行度（按开始时间归期，按完整耗时计算）\n\n'
            '| 维度 | 轮次 | 重叠 >2s | 同需求重叠 >2s | 有效并发 | 并行时间占比 | 峰值 |\n'
            '|---|---|---|---|---|---|---|\n')
    groups = [('全局', {'全部': parallelism['all']}), ('阶段', parallelism['by_stage']),
              *parallelism['by_lead'].items()]
    for label, stages in groups:
        for stage, d in stages.items():
            concurrency = d['effective_concurrency']
            share = d['parallel_time_share']
            w.write(f"| {label} · {stage} | {d['runs']} | {d['overlapped_runs']} | {d['same_req_overlapped_runs']} "
                    f"| {concurrency if concurrency is not None else '-'} "
                    f"| {format(share, '.1%') if share is not None else '-'} | {d['peak']} |\n")

    w.write('\n### 主会话同回合扇出\n\n'
            '| Lead | 阶段 | 派发回合 | 并行回合 | 扇出率 | 最大扇出 |\n'
            '|---|---|---|---|---|---|\n')
    for lead, stages in [('全体', fanout), *fanout['by_lead'].items()]:
        for key, label in [('recon', '侦察'), ('exec', '施工'), ('all', '全部')]:
            if key in stages:
                d = stages[key]
                rate = d['fanout_rate']
                w.write(f"| {lead} | {label} | {d['turns']} | {d['parallel_turns']} "
                        f"| {format(rate, '.1%') if rate is not None else '-'} | {d['max_fanout']} |\n")

    w.write('\n### 疑似错失并行线索（供抽查）\n\n')
    candidates = parallelism['serial_candidates']
    for key, label in [('long_solo_recon', '长时间单路侦察'), ('serial_multi_exec', '相邻独立施工'),
                       ('wide_solo_exec', '跨模块单路施工')]:
        rows = candidates[key]
        w.write(f"- {label}（{len(rows)} 条）\n")
        for r in rows:
            if key == 'serial_multi_exec':
                match = (f"同需求 {r['req']}" if r['match'] == 'req'
                         else f"同日同工作目录，需求 {r['first_req'] or '-'} → {r['second_req'] or '-'}")
                w.write(f"  - `{r['first_run']}`（{r['first_secs']}s）→ `{r['second_run']}`（{r['second_secs']}s），"
                        f"间隔 {r['gap_secs']:g}s，Lead {r['lead']}，{match}\n")
            else:
                detail = ('、'.join(r['areas']) if key == 'wide_solo_exec'
                          else f"{r['label'] or '-'} / {r['verdict'] or '未记'}")
                w.write(f"  - `{r['run']}`（{r['secs']}s），任务 {r['task']}，Lead {r['lead']}，{detail}\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--since', required=True); ap.add_argument('--until')
    ap.add_argument('--out', help='报告目录，默认 $AGENT_RETRO_DIR/<年>-W<周>（AGENT_RETRO_DIR 默认 $RSTACK_HOME/agent-retro）；不能指向 rstack 仓库内')
    ap.add_argument('--include-retro', action='store_true', help='不排除复盘会话（默认丢掉发起复盘之后的记录：它们引用的例子会被重复计数）')
    a = ap.parse_args()
    since = dt.datetime.fromisoformat(a.since).timestamp()
    until = dt.datetime.fromisoformat(a.until).timestamp() if a.until else dt.datetime.now().timestamp()
    retro_dir = paths.retro_dir()
    if a.out is None:
        year, week, _ = dt.datetime.fromtimestamp(until).isocalendar()
        a.out = retro_dir / f'{year}-W{week:02d}'
    paths.refuse_repo_out(a.out)  # 扫描前就拦，别白跑一遍
    cfg = load_config()
    agy_extra = sessions.agy_config_dirs(cfg)
    if agy_extra is None: sys.exit('扫描配置 agy_brain_dirs 无效：应为路径字符串或字符串列表')
    if sk.exclude_repo_globs(cfg) is None: sys.exit('扫描配置 exclude_skill_repo_globs 无效：应为路径通配符字符串或字符串列表')
    A = Acc(cfg); W = (since, until)
    delegated = sessions.delegated_ids([paths.state_dir() / 'delegate' / 'runs'])
    retro_cuts = {}

    def record_cut(path, label, find_cut):
        cut = None if a.include_retro else find_cut(path)
        if cut is None:
            return float('inf')
        retro_cuts[str(path)] = cut
        A.excluded.append(label + '@' + dt.datetime.fromtimestamp(cut).strftime('%m-%d %H:%M'))
        return cut

    claude_files = []
    for path in sessions.discover_claude():
        if path.stat().st_mtime < since or claude_is_automated(path, delegated):
            continue
        cut = record_cut(path, path.name[:8], retro_start)
        if cut > since:
            claude_files.append((path, cut))

    codex_files = []
    for path, _ in sessions.discover_codex(include_archived=True):
        if path.stat().st_mtime < since:
            continue
        meta = sessions.codex_session_meta(path)
        sids = set(meta.get('ids') or ())
        if isinstance(meta.get('id'), str) and meta['id']:
            sids.add(meta['id'])
        if meta.get('is_subagent') or meta.get('is_bot') or sessions.is_bot_cwd(meta.get('cwd')):
            continue
        if any(('codex', sid) in delegated for sid in sids):
            continue
        cut = record_cut(path, path.name[-18:-6], retro_start)
        if cut > since:
            codex_files.append((path, cut))

    convs, sub = [], 0
    for brain in sessions.agy_brain_dirs(agy_extra, include_t3=True):
        meta = sessions.agy_summaries(brain)
        for cid, f in sessions.agy_conversations(brain):
            if os.path.getmtime(f) < since: continue
            m = meta.get(cid)
            if m and m.depth is not None and m.depth > 0:
                sub += 1
                continue
            if ('agy', cid) in delegated or (m and any(sessions.is_bot_cwd(cwd) for cwd in m.workspaces)):
                continue
            cut = record_cut(f, cid[:8], agy_retro_start)
            if cut > since:
                convs.append((f, cid, m, cut))
    scan_claude(claude_files, A, W); scan_codex(codex_files, A, W); scan_agy(convs, A, W)

    lead_ledger = _load('lead_ledger', ('..', '..', 'agent-lead', 'scripts', 'ledger.py'))
    lead_timing = _load('lead_timing', ('..', '..', 'agent-lead', 'scripts', 'timing.py'))
    ledger_params = inspect.signature(lead_ledger.retro_report).parameters
    ledger_kwargs = {}
    if 'agy_extra' in ledger_params:
        ledger_kwargs['agy_extra'] = agy_extra
    if 'retro_cuts' in ledger_params:
        ledger_kwargs['retro_cuts'] = retro_cuts
    lead_eff = lead_ledger.retro_report(since, until, **ledger_kwargs)
    timing_kwargs = {'retro_cuts': retro_cuts}
    if 'agy_extra' in inspect.signature(lead_timing.analyze).parameters:
        timing_kwargs['agy_extra'] = agy_extra
    lead_tim = lead_timing.analyze(since, until, **timing_kwargs)
    lead_metrics = {
        **lead_eff,
        'timing': {
            'dispatched_sessions': lead_tim['dispatched_sessions'],
            'nudges': {k: v for k, v in lead_tim['nudges'].items() if k != 'dispatched_outcomes'},
            'missed_heavy_count': lead_tim['missed_heavy_count'],
            'missed_heavy': lead_tim['missed_heavy'],
            'fanout': lead_tim['fanout'],
        },
    }
    cov = {k: {'sessions': len(v['sessions']), 'branches': sorted(v['branches'])} for k, v in sorted(A.C.items(), key=lambda kv: -len(kv[1]['sessions']))}
    sess = {s for v in A.C.values() for s in v['sessions']}
    counts = {k: A.B[k]['count'] for k in TOOL_METRICS}
    tc = max(A.M['tool_calls'], 1)
    help_metrics = {'sessions': len(A.help_sess), 'top': A.help_cmd.most_common(15)}
    if A.cheatsheet:
        help_metrics['sessions_loaded_cheatsheet'] = len(A.help_sess & A.sheet_sess)
    metrics = {
        'metrics_version': METRICS_VERSION, 'since': a.since,
        'until': a.until or dt.datetime.fromtimestamp(until).strftime('%Y-%m-%dT%H:%M'),
        'sessions': {'claude': sum(s.startswith('cl:') for s in sess), 'codex': sum(s.startswith('cx:') for s in sess),
                     'agy': sum(s.startswith('ag:') for s in sess)},
        'excluded_retro_sessions': sorted(A.excluded), 'excluded_agy_subagents': sub, 'user_turns': A.M['user_turns'], 'tool_calls': A.M['tool_calls'], **counts,
        'rates': {k + '_per_1k_tools': round(count * 1000 / tc, 1) for k, count in counts.items()},
        'help': help_metrics,
        'skill_usage': dict(A.skills.most_common()), 'error_kinds': dict(A.errk.most_common()),
        'hook_hits': hook_hits(W), 'flows': A.F.report(), 'lead': lead_metrics,
        'skills': A.S.report(cfg, sorted(r for r in A.roots if os.path.isdir(r)), since, until,
                             sk.history(retro_dir / 'metrics.jsonl', since)),
        'coverage': cov,
    }
    os.umask(0o077)
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, 'metrics.json'), 'w', encoding='utf-8') as report:
        json.dump(metrics, report, ensure_ascii=False, indent=2)
    with open(os.path.join(a.out, 'turns.tsv'), 'w') as w:
        for ts, kind, src, tag, t in sorted(A.turns):
            w.write(f"{dt.datetime.fromtimestamp(ts).strftime('%m-%d %H:%M')}\t{kind}\t{src}\t{tag}\t{t}\n")
    with open(os.path.join(a.out, 'samples.md'), 'w') as w:
        w.write(f"# 扫描样本 {a.since} ~ {metrics['until']}\n\n"
                f"指标 v{METRICS_VERSION}，{sum(metrics['sessions'].values())} 个会话，"
                f"{metrics['user_turns']} 条用户消息，{metrics['tool_calls']} 次工具调用。\n\n"
                "完整指标见 `metrics.json`。短消息与预标注见 `turns.tsv`。\n")
        for k in (*TOOL_METRICS, 'self_correction'):
            bucket = A.B[k]
            if bucket['samples']:
                w.write(f"\n## {k} 样本\n\n" + '\n'.join('- ' + s for s in spread(bucket['samples'])) + '\n')
        if metrics['hook_hits']:
            w.write('\n## Hook 命中\n\n' + '\n'.join(f'- {key}：{count}' for key, count in metrics['hook_hits'].items()) + '\n')
        w.write('\n## 高频高成本流程（实例数 × 平均步数，不看成败）\n\n| 领域 | 实例 | 会话 | 总步 | 均步 | 最大 | 分钟 | help | 专用工具采用率 | 常见签名 |\n|---|---|---|---|---|---|---|---|---|---|\n')
        for r in metrics['flows']['top']:
            w.write(f"| {r['domain']} | {r['instances']} | {r['sessions']} | {r['steps']} | {r['mean_steps']} | {r['max_steps']} | {r['minutes']} | {r['help']} | {'-' if r['tool_share'] is None else r['tool_share']} | {'; '.join(f'{s}×{n}' for s, n in r['top_sigs'])} |\n")
        w.write('\n最费步的一次（看完整轨迹用 turn.py）：\n\n' + '\n'.join(f"- {r['domain']}〔{r['example']['src']}〕{r['example']['user']} → {' / '.join(r['example']['seq'])}" for r in metrics['flows']['top'][:6]) + '\n')
        entities = metrics['flows'].get('repeated_entities')
        if entities:
            w.write('\n跨 ≥3 个会话反复出现的 ID / 坐标（每次都要重新查或手写）：\n\n' + '\n'.join(f'- {k}：{n} 个会话 {c} 次，{t}' for k, n, c, t in entities) + '\n')
        w.write(f"\n临时手写的带鉴权请求包装脚本：{metrics['flows']['adhoc_wrappers']}\n")
        L = metrics['lead']; LT = L['efficiency']['tokens']; LTM = L['timing']
        share = '-' if LT['dispatch_input_share'] is None else f"{LT['dispatch_input_share']:.0%}"
        w.write(f"\n## 委派效果与效率（agent-lead：已评任务 {L['scored_tasks']}/{L['tasks_total']}，派发占总输入 {share}）\n\n"
                f"- 总览：一次通过 {L['one_pass']}/{L['scored_tasks']}，最终通过 {L['final_pass']}/{L['scored_tasks']}，"
                f"手修 {L['hand_fixed']}，非通过原因 {L['causes'] or '无'}，契约缺口 {L['gaps'] or '无'}\n"
                f"- token：主会话（{LT['main_sessions']} 会话）输入 {LT['main_in'] / 1e6:.1f}M（缓存 {LT['main_cached'] / 1e6:.1f}M）输出 {LT['main_out'] / 1e6:.2f}M；"
                f"派发输入 {LT['dispatch_in'] / 1e6:.1f}M（缓存 {LT['dispatch_cached'] / 1e6:.1f}M）输出 {LT['dispatch_out'] / 1e6:.2f}M（外移占比 {share}）\n"
                f"- 执行摩擦：{L['efficiency']['runs']} 轮，总命令 {L['efficiency']['cmds']}，失败命令 {L['efficiency']['failed_cmds']}，环境/超时 {L['efficiency']['env_failures']}；"
                f"用过派发的主会话 {LTM['dispatched_sessions']} 个，疑似漏派（只读 ≥60 且 0 派发）{LTM['missed_heavy_count']} 个\n")
        if L['by_stage'] or L['by_lead']:
            w.write('\n| 维度 | 任务 | 一次通过 | 最终通过 | 均轮 | 手修 | 均秒 | 非通过原因 |\n|---|---|---|---|---|---|---|---|\n')
            for tag, d in [('阶段·' + k, v) for k, v in L['by_stage'].items()] + [('Lead·' + k, v) for k, v in L['by_lead'].items()]:
                w.write(f"| {tag} | {d['tasks']} | {d['one_pass']}/{d['tasks']} | {d['final_pass']}/{d['tasks']} "
                        f"| {d['mean_rounds']} | {d['hand_fixed']} | {d['mean_secs']}s | {d['causes'] or '无'} |\n")
        RO = L['reopened']
        if L['gap_details']:
            w.write('\n契约缺口明细（--gap-detail，归纳契约总在哪类地方缺）：\n\n' + '\n'.join(
                f"- {x['task']}〔{x['gap'] or '-'}〕{x['detail']}" for x in L['gap_details']) + '\n')
        if RO['tasks']:
            w.write(f"\n跨期返工（往期首派、本期又有轮次；往期的一次通过可能需要重新看待）：{RO['tasks']} 个任务 {RO['rounds']} 轮，"
                    f"非通过原因 {RO['causes'] or '无'}，契约缺口 {RO['gaps'] or '无'}\n\n" + '\n'.join(
                        f"- {x['task']}：往期 {x['rounds_before']} 轮 → 本期 {x['rounds_in_window']} 轮，当前结论 {x['verdict'] or '未记'}"
                        f"{'，手修' if x['hand_fixed'] else ''}" for x in RO['items']) + '\n')
        if L['reviews']:
            w.write('\n独立评审与代码审查：\n\n| 阶段·模型 | 轮 | 有采纳轮 | 采纳 / 驳回（采纳率） | 漏报 | 均秒 |\n|---|---|---|---|---|---|\n')
            for k, d in L['reviews'].items():
                rt = '-' if d['accept_rate'] is None else f"{d['accept_rate']:.0%}"
                w.write(f"| {k} | {d['rounds']} | {d['with_accepted']} | {d['accepted']} / {d['rejected']}（{rt}） | {d['missed']} | {d['mean_secs']}s |\n")
        if L['efficiency']['slowest']:
            w.write('\n最慢派发轮次：\n\n' + '\n'.join(
                f"- {r['secs']}s `{r['run']}`（{r['stage']} / Lead={r['lead']} / {r['model']}）：命令 {r['cmds']}，失败 {r['fail']}，环境类 {r['env']}，原因 {r['cause'] or '-'} {r['env_samples']}"
                for r in L['efficiency']['slowest']) + '\n')
        if LTM['missed_heavy']:
            w.write('\n疑似漏派主会话（累计只读 ≥60 且 0 次派发，用 turn.py 看开头为何未委派）：\n\n' + '\n'.join(
                f"- 〔{r['src']}〕{r['host']}/{r['lead_model']}：累计只读 {r['reads']}、最长连读 {r['max_streak']} → {r['user']}"
                for r in LTM['missed_heavy']) + '\n')
        if L['unscored']:
            w.write(f"\n未复核记账（缺 ledger.py note）：{', '.join(L['unscored'])}\n")
        write_parallelism(w, L['efficiency']['parallelism'], LTM['fanout'])
        S = metrics['skills']
        w.write(f"\n## 技能盘点（清单 {S['installed']} 个，本期用过 {S['used']} 个，历史 {S['history_days']} 天）\n\n"
                '| 技能 | 范围 | 会话 | 宿主 | 点名 / 自动 | 描述字数 | 每周会话 |\n|---|---|---|---|---|---|---|\n')
        for n, r in S['by_skill'].items():
            if r['sessions']:
                w.write(f"| {n} | {r['scope']} | {r['sessions']} | {' '.join(f'{k}{v}' for k, v in r['by_host'].items())} | {r['explicit']} / {r['auto']} "
                        f"| {r['desc_chars']} | {' '.join(f'{k[-3:]}:{v}' for k, v in r['weekly'].items())} |\n")
        w.write('\n候选（提示，进确认表前看描述、正文和会话原文）：\n\n' + '\n'.join(f"- {c['action']}：{c['skill']}，{c['why']}" for c in S['candidates']) + '\n')
        w.write(f"\n清单外出现的名字（内置、已删除、非标准目录或路径误匹配）：{S['unlisted']}\n")
    brief = {k: v for k, v in metrics.items() if k not in ('coverage', 'flows', 'skills', 'lead')}
    brief['flows_top'] = [(r['domain'], r['instances'], r['mean_steps'], r['tool_share']) for r in metrics['flows']['top'][:8]]
    stages = lead_eff['efficiency']['parallelism']['by_stage']
    fanout = lead_tim['fanout']
    brief['lead'] = {
        'tasks': f"{lead_metrics['scored_tasks']}/{lead_metrics['tasks_total']}",
        'unscored': len(lead_metrics['unscored']),
        'one_pass': lead_metrics['one_pass'],
        'hand_fixed': lead_metrics['hand_fixed'],
        'causes': lead_metrics['causes'],
        'by_lead': {k: f"{v['one_pass']}/{v['tasks']}" for k, v in lead_metrics['by_lead'].items()},
        'reopened': lead_metrics['reopened']['tasks'],
        'dispatch_input_share': lead_metrics['efficiency']['tokens']['dispatch_input_share'],
        'env_failures': lead_metrics['efficiency']['env_failures'],
        'missed_heavy_count': lead_metrics['timing']['missed_heavy_count'],
        'recon_concurrency': stages['侦察']['effective_concurrency'],
        'exec_concurrency': stages['施工']['effective_concurrency'],
        'recon_fanout_turns': fanout['recon']['parallel_turns'],
        'exec_fanout_turns': fanout['exec']['parallel_turns'],
        'recon_fanout_rate': fanout['recon']['fanout_rate'],
        'exec_fanout_rate': fanout['exec']['fanout_rate'],
    }
    brief['covered_projects'] = len(cov)
    brief['skills'] = {k: metrics['skills'][k] for k in ('installed', 'used')}
    brief['skills']['candidates'] = len(metrics['skills']['candidates'])
    print(json.dumps(brief, ensure_ascii=False))

if __name__ == '__main__':
    main()
