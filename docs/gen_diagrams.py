#!/usr/bin/env python3
"""Generate the English and Chinese README architecture diagrams."""
import argparse
from html import escape
from pathlib import Path

BG = "#FAF9F5"
INK = "#141413"
MUTED = "#6F6B62"
CLAY = "#C9603F"       # Terracotta（主强调：agent-lead、关键步骤）
CLAY_SOFT = "#FBEAE3"  # 编号底色
GRAY = "#8A867C"
SAGE = "#6E8A55"       # Sage（动态资产、agent-retro）
SAGE_SOFT = "#EAF0E4"
BLUE = "#4D7AA6"       # Slate blue（记录、agent-memory）
BLUE_SOFT = "#EAF1F8"
FONT = ("-apple-system, BlinkMacSystemFont, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', "
        "'Noto Sans CJK SC', 'Source Han Sans SC', 'WenQuanYi Zen Hei', 'Segoe UI', sans-serif")

STYLES = {
    "step":   dict(fill="#FFFFFF", stroke=CLAY, sw=1.6, dash=None),
    "plain":  dict(fill="#FFFFFF", stroke="#E4DFD4", sw=1.2, dash=None),
    "input":  dict(fill="#F0EDE5", stroke="#E4DFD4", sw=1.2, dash=None),
    "dyn":    dict(fill="#FFFFFF", stroke=SAGE, sw=1.6, dash=None),
    "blue":   dict(fill="#FFFFFF", stroke=BLUE, sw=1.6, dash=None),
    "static": dict(fill="#F0EDE5", stroke="#CBC5B8", sw=1.2, dash="4 3"),
    "record": dict(fill="#EEF3F8", stroke="#BACBDD", sw=1.2, dash=None),
}


def tw(s, size):
    """粗估文字宽度：CJK 按 1em，其余按 0.56em（整数累加避免不同 Python 版本浮点尾数差异）。"""
    return round(sum(100 if ord(c) > 0x2E80 else 56 for c in s) * size / 100, 2)


class SVG:
    def __init__(self, w, h, title, x_scale=1):
        self.x_scale = x_scale
        self.w, self.h, self.title, self.out = self.x(w), h, title, []

    def x(self, value):
        """Widen the English layout without stretching glyphs or vertical spacing."""
        scaled = value if self.x_scale == 1 else value * self.x_scale
        return round(scaled, 2) if isinstance(scaled, float) else scaled

    def label_width(self, label, size):
        width = tw(label, size)
        return width if self.x_scale == 1 else max(width, len(label) * size * 0.62) / self.x_scale

    def add(self, s):
        self.out.append(s)

    def text(self, x, y, s, size=12, color=INK, weight=400, anchor="start"):
        self.add(f'<text x="{self.x(x)}" y="{y}" font-size="{size}" fill="{color}" font-weight="{weight}" '
                 f'text-anchor="{anchor}">{escape(s)}</text>')

    def group(self, x, y, w, h, label, color=CLAY, label_offset=12):
        dash = "6 5"
        self.add(f'<rect x="{self.x(x)}" y="{y}" width="{self.x(w)}" height="{h}" rx="12" fill="none" stroke="{color}" '
                 f'stroke-width="1.3" stroke-dasharray="{dash}"/>')
        width = self.label_width(label, 13) + 22
        self.add(f'<rect x="{self.x(x + label_offset)}" y="{y - 9}" width="{self.x(width)}" height="18" fill="{BG}"/>')
        self.text(x + label_offset + 11, y + 5, label, 13, color, 700)

    def box(self, x, y, w, h, title, lines=(), style="step", num=None, badge=None, tsize=15):
        st = STYLES[style]
        dash = f' stroke-dasharray="{st["dash"]}"' if st["dash"] else ""
        self.add(f'<rect x="{self.x(x)}" y="{y}" width="{self.x(w)}" height="{h}" rx="8" fill="{st["fill"]}" '
                 f'stroke="{st["stroke"]}" stroke-width="{st["sw"]}"{dash}/>')
        tx = x + 13
        ty = y + 23 if lines else y + h / 2 + 5
        if num:
            self.add(f'<rect x="{self.x(tx)}" y="{ty - 14}" width="{self.x(24)}" height="19" rx="9.5" fill="{CLAY_SOFT}"/>')
            self.text(tx + 12, ty, num, 11, CLAY, 700, "middle")
            tx += 32
        self.text(tx, ty, title, tsize, INK, 700)
        if badge:
            bw = self.label_width(badge, 10) + 14
            bx = x + w - bw - 8
            self.add(f'<rect x="{self.x(bx)}" y="{y - 9}" width="{self.x(bw)}" height="18" rx="9" fill="#EAF1F8" '
                     f'stroke="#7FA3C6" stroke-width="1"/>')
            self.text(bx + bw / 2, y + 4, badge, 10, "#4D7AA6", 600, "middle")
        for i, line in enumerate(lines):
            self.text(x + 13, ty + 21 + i * 16, line, 11, MUTED)

    def arrow(self, pts, color=CLAY, dashed=False, label=None, lpos=None, head=True):
        d = "M" + " L".join(f"{self.x(a)},{b}" for a, b in pts)
        ak = {CLAY: "c", SAGE: "s", BLUE: "b"}.get(color, "g")
        mk = f' marker-end="url(#ah-{ak})"' if head else ""
        da = ' stroke-dasharray="4 4"' if dashed else ""
        self.add(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.5"{da}{mk}/>')
        if label:
            lx, ly = lpos
            wl = self.label_width(label, 11) + 12
            self.add(f'<rect x="{self.x(lx - wl / 2)}" y="{ly - 10}" width="{self.x(wl)}" height="16" rx="4" fill="{BG}"/>')
            tc = color if color in (SAGE, BLUE, CLAY) else GRAY
            self.text(lx, ly + 2, label, 11, tc if color != CLAY else MUTED, 500, "middle")

    def render(self, border=False):
        defs = "".join(
            f'<marker id="ah-{k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
            f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker>'
            for k, c in (("c", CLAY), ("g", GRAY), ("s", SAGE), ("b", BLUE)))
        bd = ' stroke="#E4DFD4" stroke-width="1.5"' if border else ""
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" width="{self.w}" '
                f'height="{self.h}" font-family="{escape(FONT)}" role="img">'
                f'<title>{escape(self.title)}</title><defs>{defs}</defs>'
                f'<rect width="{self.w}" height="{self.h}" rx="16" fill="{BG}"{bd}/>'
                + "".join(self.out) + "</svg>\n")


def agent_lead(lang):
    def tr(zh, en):
        return en if lang == "en" else zh

    s = SVG(1000, 650, tr('agent-lead：主会话当 Lead，契约派发与异构评审', 'agent-lead: Delegation by brief and cross-model review'), x_scale=1.18 if lang == "en" else 1)
    # 左侧入口
    s.box(40, 78, 140, 42, tr('新任务', 'New task'), style="plain")
    s.box(40, 196, 140, 72, tr('读多了提醒', 'Read-only nudge'), [tr('连读 25 次提醒', 'Nudge at 25 reads'), tr('每段连读仅一次', 'Once per streak')], style="plain")
    # 主会话 Lead
    s.group(200, 44, 760, 112, tr('主会话（Lead：agy / Codex / Claude Code）· 想清楚', 'Lead session (agy / Codex / Claude Code) · Plan and decide'))
    W, H, Y = 132, 66, 68
    xs = [216, 365, 514, 663, 812]
    s.box(xs[0], Y, W, H, tr('判断', 'Decide'), [tr('派不派、派哪一步', 'What to delegate')], num="01", tsize=13.5)
    s.box(xs[1], Y, W, H, tr('写契约', 'Write brief'), [tr('目标、边界与验收', 'Goals and scope')], num="02", tsize=13.5)
    s.box(xs[2], Y, W, H, tr('需求核验', 'Verify'), [tr('范围 · 衔接 · 验收', 'Scope & logs')], num="04", tsize=13.5)
    s.box(xs[3], Y, W, H, tr('整单盲审', 'Blind review'), [tr('按风险派发', 'Risk-based diff')], num="05", tsize=13.5)
    s.box(xs[4], Y, W, H, tr('裁决 · 交付', 'Adjudicate'), [tr('核实意见并交付', 'Resolve & deliver')], num="06", tsize=13.5)
    # 执行与独立视角
    s.group(200, 188, 760, 104, tr('执行与独立视角', 'Execution and independent review'), GRAY)
    s.box(365, 204, 281, 76, tr('侦察 · 施工', 'Recon · Implementation'), [tr('通用信封；代码追加施工信封', 'Common envelope + code-only rules'), tr('侦察转施工：TASK= 新会话', 'Recon to implementation: TASK=')], num="03")
    s.box(748, 212, 198, 62, tr('盲审 · 评审 · 评估', 'Review · Design · Eval'), [tr('高档只读 · 异构模型族', 'High-effort · cross-family')], tsize=13.5)
    # 自迭代
    s.group(200, 324, 760, 112, tr('自迭代 · 越用越准', 'Iteration · Improve with use'), GRAY,
            label_offset=144 if lang == "en" else 12)
    s.box(216, 350, 216, 66, tr('调整', 'Adjust'), [tr('契约模板 · 模型路由 · 阈值', 'Brief template · routing · thresholds')], style="plain")
    s.box(468, 350, 216, 72, tr('复盘', 'Retrospect'), [tr('analytics.py 离线统计', 'analytics.py · offline reports'), "timing.py · agent-retro"], style="plain")
    s.box(720, 350, 216, 72, tr('记账', 'Record'), [tr('ledger.py 自动记录与评分', 'ledger.py · logging and scoring'), tr('顺利首轮：--verdict pass', 'Clean first round: --verdict pass')], style="plain")

    s.arrow([(180, 99), (214, 99)])
    s.arrow([(348, 101), (363, 101)])
    s.arrow([(646, 101), (661, 101)])
    s.arrow([(795, 101), (810, 101)])
    s.arrow([(180, 232), (196, 232), (196, 120), (214, 120)], GRAY, dashed=True, label=tr('提醒', 'Nudge'), lpos=(196, 176))
    s.arrow([(430, 134), (430, 202)], label=tr('契约', 'Brief'), lpos=(430, 172))
    s.arrow([(580, 204), (580, 136)], label=tr('结论 / 代码', 'Findings / code'), lpos=(580, 172))
    s.arrow([(330, 350), (330, 136)], GRAY, dashed=True, label=tr('改进', 'Improve'), lpos=(330, 306))
    s.arrow([(774, 134), (774, 210)], label=tr('基线 / 方案', 'Diff / design'), lpos=(774, 172))
    s.arrow([(880, 212), (880, 136)], label=tr('意见 · 裁决', 'Feedback'), lpos=(880, 172))
    s.arrow([(728, 134), (728, 348)], GRAY, label=tr('每轮', 'Each round'), lpos=(728, 306))
    s.arrow([(720, 383), (686, 383)], GRAY)
    s.arrow([(468, 383), (434, 383)], GRAY)

    # 契约七栏
    s.group(40, 470, 920, 160, tr('契约 · 执行者按字面执行，每栏语义固定', 'Brief · Executors follow the requirements in all seven sections'))
    cols = [(tr('硬不变量', 'Invariants'), tr('核实过的规则', 'Verified rules'), tr('对不上必停', 'Stop on mismatch')),
            (tr('行为范围', 'Scope'), tr('写行为和起点', 'Behavior, baseline'), tr('不写文件清单', 'Skip file lists')),
            (tr('未决口径', 'Open decisions'), tr('没拍板的取舍', 'Pending trade-offs'), tr('能问先问', 'Ask early')),
            (tr('待核假设', 'Assumptions'), tr('没亲手验证的', 'Unverified facts'), tr('动手前只读核', 'Read-only preflight')),
            (tr('业务风险', 'Risk'), tr('红线与本次', 'Red lines and'), tr('放行的写操作', 'allowed writes')),
            (tr('现场自决', 'Local decisions'), tr('编号、命名等', 'IDs, names, etc.'), tr('机械事实它定', 'Resolve from repo')),
            (tr('已知', 'Known facts'), tr('核实过的事实', 'Verified facts'), tr('附来源和 id', 'Sources and IDs'))]
    cw, gap = 118, 10
    for i, (t, a, b) in enumerate(cols):
        s.box(56 + i * (cw + gap), 494, cw, 70, t, [a, b], style="step" if i in (0, 3) else "plain", tsize=14)
    s.text(56, 590, tr('返工归因 cause：brief 契约 · env 环境 · capability 能力 · right_stop 本该停', 'Rework causes: brief · env (environment) · capability · right_stop (correctly stopped)'), 11.5, MUTED)
    s.text(56, 610, tr('契约缺口 gap：scope 范围画窄 · undecided 口径未定 · fact 事实写错 · external 外部行为不清 · conflict 约束冲突', 'Brief gaps: scope (too narrow) · undecided · fact (incorrect) · external (unclear behavior) · conflict'),
           11.5, MUTED)
    return s.render()


def agent_retro(lang):
    def tr(zh, en):
        return en if lang == "en" else zh

    s = SVG(1000, 622, tr('agent-retro：每周复盘与分层验收', 'agent-retro: Weekly retrospective and verification'), x_scale=1.18 if lang == "en" else 1)
    s.group(38, 45, 924, 154, tr('每周复盘 · 四步', 'Weekly retrospective · Four steps'))
    steps = [
        (tr('核验上期', 'Verify prior changes'), [tr('检查待验证项及复现证据', 'Check pending items and evidence'), tr('无新场景时继续待验证', 'Keep unobserved outcomes pending')]),
        (tr('扫描与分诊', 'Scan and triage'), [tr('通读短消息，按线索人工分诊', 'Read and classify short messages'), tr('检查流程、委派、技能与 guard', 'Inspect flows, delegation and skills')]),
        (tr('追踪与确认', 'Trace and confirm'), [tr('用 turn.py 回看拐点四问', 'Use turn.py and four questions'), tr('用户逐条确认，最多五项', 'Confirm up to five fixes')]),
        (tr('实施与归档', 'Apply and archive'), [tr('按层验收已批准的改动', 'Verify approved fixes by tier'), tr('写报告和台账，下期跟进', 'Archive findings for follow-up')]),
    ]
    xs = [52, 280, 508, 736]
    for index, (x, (title, lines)) in enumerate(zip(xs, steps), 1):
        s.box(x, 72, 212, 84, title, lines, num=f"{index:02}", tsize=14)
    for left, right in zip(xs, xs[1:]):
        s.arrow([(left + 212, 114), (right - 2, 114)])
    s.arrow([(842, 156), (842, 177), (158, 177), (158, 158)], GRAY, dashed=True,
            label=tr('下期回填', 'Next period'), lpos=(500, 177))

    s.group(38, 230, 924, 152, tr('扫描产物 · METRICS_VERSION = 14', 'Scan outputs · METRICS_VERSION = 14'), GRAY)
    outputs = [
        ("turns.tsv", [tr('短用户消息与可选提示列', 'Short user messages and hints'), tr('人工判读纠正与追问', 'Classify interventions manually')]),
        ("metrics.json", [tr('工具报错、拦截与 help / 千次', 'Errors, blocks and help per 1k calls'), tr('流程、委派、守卫与覆盖', 'Flows, delegation, hooks, coverage'), tr('实体与速查表统计可选', 'Optional entities and cheat sheets'), tr('包装脚本保留汇总', 'Aggregate wrapper counts')]),
        ("samples.md", [tr('只摘录样本，完整指标见 JSON', 'Excerpts and a pointer to full metrics'), tr('按需用 turn.py 回看轨迹', 'Inspect traces with turn.py')]),
        (tr('技能信号', 'Skill signals'), [tr('技能或插件闲置 28 天', 'Skills or plugins idle for 28 days'), tr('低用量且描述长', 'Long descriptions, low use'), tr('显式 /name 占比高', 'High explicit /name ratio')]),
    ]
    for x, (title, lines) in zip(xs, outputs):
        s.box(x, 254, 212, 115, title, lines, style="record", tsize=14)

    s.group(38, 413, 924, 152, tr('定位、验收与留档', 'Diagnosis, verification and records'), SAGE)
    details = [
        (tr('拐点四问', 'Four questions'), [tr('偏离在哪？缺了哪个信号？', 'Where did it diverge? Which signal?'), tr('修哪一层？如何证明收敛？', 'Which layer? How to verify?')]),
        (tr('确定性测试', 'Deterministic tests'), [tr('脚本、hook、台账行为', 'Scripts, hooks and ledger behavior'), tr('单元测试 + 固定夹具', 'Unit tests and fixtures')]),
        (tr('只读模型回放', 'Read-only model replay'), [tr('高风险提示词与行为规则', 'High-risk prompts and behavior'), tr('实时工作区与有效断言', 'Live workspace and assertions'), tr('--only 按 ID 合并结果', 'Merge --only results by ID')]),
        (tr('记录与后续', 'Records and follow-up'), ["retro.md · ledger/changes.md", "metrics.jsonl", tr('按需检查复盘流程', 'On-demand process checklist')]),
    ]
    for x, (title, lines) in zip(xs, details):
        s.box(x, 437, 212, 104, title, lines, style="dyn", tsize=14)
    s.text(52, 593, tr('优先在拐点提供有效信号：前置检查、工具或守卫；按指标版本与配置核对跨期可比性。', 'Prefer preflight checks, tools or guards at the turning point. Compare periods with compatible metric versions and configuration.'), 11, MUTED)
    return s.render()


def agent_memory(lang):
    def tr(zh, en):
        return en if lang == "en" else zh

    s = SVG(1000, 748, tr('agent-memory：每晚提炼跨端共识并做存量复核，供三家 agent 检索与纠错回流', 'agent-memory: Nightly distillation, review, lookup and correction across three harnesses'), x_scale=1.22 if lang == "en" else 1)
    # 输入
    s.group(38, 45, 180, 270, tr('输入 · 会话与反馈', 'Sessions and feedback'), GRAY)
    for i, (t, a) in enumerate([(tr('agy 会话', 'agy sessions'), tr('含 T3 Code 里的 agy', 'Includes agy in T3 Code')), (tr('Codex 会话', 'Codex sessions'), tr('排除派发和无头调用', 'Skip delegated / headless')),
                                (tr('Claude 会话', 'Claude sessions'), tr('含 worktree，不含子代理', 'Worktrees, no subagents')), (tr('便条与纠错', 'Notes and reports'), "note · report → inbox/")]):
        s.box(52, 64 + i * 61, 152, 54, t, [a], style="input", tsize=14)
    # 流水线
    s.group(232, 45, 530, 270, tr('每晚 03:30 · 增量四步 → 存量复核', 'Nightly 03:30 · Increment and review'))
    X, W, H = [246, 374, 502, 630], 118, 90
    steps = [("01", tr('收集', 'Collect'), [tr('按水位增量读', 'Read from watermark'), tr('排 bot/.no-memory', 'Skip bots, .no-memory'), tr('凭证过滤', 'Filter credentials')], tr('程序', 'Script')),
             ("02", tr('提炼', 'Distill'), [tr('排评测·过代码测', 'Skip evals, validate'), tr('引文与候选 ID', 'Quotes and IDs'), tr('stdin 传参', 'Pass args via stdin')], "codex"),
             ("03", tr('整理', 'Merge'), [tr('后证据更新旧命题', 'Use newer evidence'), tr('操作与便条处置', 'Operations and notes'), tr('评测候选 skip', 'Skip eval candidates')], "codex"),
             ("04", tr('发布', 'Publish'), [tr('逐条校验·原子提交', 'Validate, commit'), tr('增量与复核分批', 'Separate review'), tr('双轨 revert', 'Two revert paths')], tr('程序', 'Script'))]
    for x, (n, t, l, b) in zip(X, steps):
        s.box(x, 72, W, H, t, l, num=n, badge=b, tsize=14)
    s.arrow([(218, 117), (244, 117)], GRAY)
    for a, b in zip(X, X[1:]):
        s.arrow([(a + W, 117), (b - 2, 117)])
    s.box(246, 200, 118, 70, tr('触发', 'Trigger'), [tr('每晚 systemd', 'Nightly systemd'), "--until · --no-review"], style="input", tsize=14)
    s.box(374, 200, 246, 70, tr('增量后 · 存量复核 review', 'Review after increment'), [tr('报告 · 路径变更 · 绝对日期已过期', 'Reports, changed paths, expired dates'), tr('固定条目版本 → 写 review-state', 'Bind review state to entry version')],
          style="blue", badge="codex", tsize=13.5)
    s.box(630, 200, 118, 70, tr('运行记录', 'Run records'), [tr('log/ 统计与复核', 'log/ stats and review'), tr('变更、冲突与积压', 'Changes and backlog')], style="record", tsize=14)
    s.arrow([(305, 198), (305, 164)], GRAY, dashed=True)
    s.arrow([(620, 235), (628, 235)], BLUE)
    s.arrow([(689, 162), (689, 198)], GRAY)
    # 记忆库
    s.group(786, 45, 176, 270, tr('记忆库 · 私有 git', 'Memory · Private Git'), GRAY)
    for i, (t, a) in enumerate([("MEMORY.md", tr('全局条目 + 项目入口', 'Global and project links')), ("global/", tr('跨项目的条目', 'Cross-project entries')),
                                (tr('projects/<仓库>/', 'projects/<repo>/'), tr('项目索引与条目', 'Project index and entries')), (".state/", tr('水位、待处理、复核态', 'Watermarks, pending, review'))]):
        s.box(798, 64 + i * 61, 152, 54, t, [a], style="record", tsize=14)
    s.arrow([(748, 117), (796, 117)])

    # 使用
    s.group(38, 350, 924, 114, tr('使用 · 三家共用一份全局约定', 'Usage · Shared global instructions'),
            label_offset=108 if lang == "en" else 12)
    for i, (t, a, b) in enumerate([("agy", tr('GEMINI.md 全局约定', 'GEMINI.md rules'), tr('放行 note/find/report', 'Allow note/find/report')),
                                   ("Codex", tr('AGENTS.md 全局约定', 'AGENTS.md rules'), tr('便条目录可写', 'Writable inbox')),
                                   ("Claude Code", tr('CLAUDE.md 全局约定', 'CLAUDE.md rules'), tr('agent-memory 技能', 'agent-memory skill'))]):
        s.box(52 + i * 162, 374, 150, 70, t, [a, b], style="dyn", tsize=14)
    s.box(538, 374, 200, 70, "find · note · report", [tr('find 读取固定 Git 快照', 'find: fixed Git snapshot'), tr('report 无需发布锁', 'report: no publish lock')], tsize=14)
    s.box(750, 374, 198, 70, tr('优先级最低', 'Lowest priority'), [tr('全局约定 > 仓库现状 >', 'Global rules > repo state >'), tr('agent 原生记忆 > 全局记忆', 'native memory > global memory')], style="plain", tsize=14)
    s.arrow([(874, 315), (874, 372)], label=tr('按需读条目', 'Read on demand'), lpos=(874, 333))
    s.arrow([(128, 372), (128, 317)], GRAY, dashed=True, label=tr('会话 · note · report', 'Sessions · note · report'), lpos=(128, 336))

    # 条目
    s.group(38, 496, 924, 232, tr('条目 · 四类各有口径，正文格式统一', 'Entries · Four types, shared body format'))
    kinds = [(tr('user · 用户是谁', 'user · Profile'), [tr('角色、专长、背景', 'Role, expertise, background'), tr('跨项目的个人偏好', 'Cross-project preferences'), tr('项目内偏好归 project', 'Repo preferences go in project'), tr('Why、How 可省', 'Why and How optional')]),
             (tr('feedback · 怎么干活', 'feedback · How to work'), [tr('说成一般要求的纠正', 'Generalized corrections'), tr('长期授权、指定的默认做法', 'Standing approval and defaults'), tr('不收单次纠正和拍板', 'Skip one-off decisions and fixes'), tr('必须有 Why 和 How', 'Why and How required')]),
             (tr('project · 看不出的决定', 'project · Hidden decisions'), [tr('选择理由、否决与重开条件', 'Rationale, vetoes, when to reopen'), tr('跨仓约定、发布边界、归属', 'Cross-repo rules, releases, ownership'), tr('不收进展和一次性安排', 'Skip progress and one-offs'),
                                       tr('必须有 Why', 'Why required')]),
             (tr('reference · 东西在哪', 'reference · Where to look'), [tr('主机、看板、频道、入口命令', 'Hosts, dashboards, channels, CLI'), tr('≤15 行列表，不记凭证', 'Up to 15 lines, no credentials'), tr('多步流程写进仓库文档', 'Multi-step tasks go in repo docs'),
                                     tr('Why、How 可省', 'Why and How optional')])]
    for i, (t, l) in enumerate(kinds):
        s.box(52 + i * 228, 522, 216, 110, t, l, style="step" if i in (1, 2) else "plain", tsize=14)
    s.text(52, 660, tr('正文：结论 → Why: 理由 → How to apply: 何时、怎么用；frontmatter 五个字段 name · description · type · sources · confirmed', 'Body: conclusion → Why → How to apply. Frontmatter: name · description · type · sources · confirmed'), 11.5, MUTED)
    s.text(52, 682, tr('范围看目录：默认记到会话所在仓库，用户明确泛化或与仓库无关才进 global/；不新建项目', "Default to the session's repo. Use global/ for general or repo-independent facts. Never create projects."), 11.5, MUTED)
    s.text(52, 704, tr('不记：读代码能知道的、进展和一次性安排、助手的推测、凭证和第三方隐私、原始对话', 'Exclude facts in code, progress, one-offs, guesses, credentials, third-party details and raw transcripts.'), 11.5, MUTED)
    return s.render()


def rstack_overview(lang):
    def tr(zh, en):
        return en if lang == "en" else zh

    s = SVG(1200, 804, tr('rstack：让 Agent 越用越准的三件套（agent-lead · agent-memory · agent-retro）', 'rstack: Three skills that improve your agent setup over time'), x_scale=1.16 if lang == "en" else 1)

    # 1. 顶部标题栏（适合独立发社交媒体的自解释抬头）
    s.add(f'<rect x="{s.x(44)}" y="28" width="{s.x(68)}" height="24" rx="12" fill="{CLAY_SOFT}"/>')
    s.text(78, 44, "rstack", 12.5, CLAY, 700, "middle")
    s.text(124, 46, tr('让 Agent 越用越准的三件套', 'Three skills for improving your agent setup'), 21, INK, 700)
    s.text(44, 73, tr('每次任务契约派发省上下文  ·  每晚定时提炼跨端共识  ·  每周复盘把失误沉淀成环境资产', 'Delegate by brief per task · Distill shared decisions nightly · Turn mistakes into fixes each week'), 13, MUTED)

    s.add(f'<rect x="{s.x(856)}" y="24" width="{s.x(300)}" height="54" rx="10" fill="#FFFFFF" stroke="#E4DFD4" stroke-width="1.2"/>')
    s.text(1006, 44, tr('底层三端互通 · 任意主线程可当 Lead', 'Any of the three harnesses can lead'), 11, GRAY, 600, "middle")
    s.text(1006, 65, "Antigravity (agy)  ·  Codex  ·  Claude Code", 13, INK, 700, "middle")

    # 2. 顶部共享环境资产层（左右内边距严格对称 16px）
    s.group(44, 102, 1112, 92, tr('共享环境资产层 · 三端实时读取，记忆与复盘持续写回', 'Shared environment · Three harnesses read it live, memory and retro write updates'), SAGE)
    assets = [
        (tr('全局约定 AGENTS.md', 'Global rules in AGENTS.md'), [tr('统一委派判断与红线（三端软链同源）', 'Shared delegation rules via symlinks')], "plain"),
        (tr('三套技能与封装脚本', 'Three skills and their scripts'), ["dispatch.sh · scan.py · rstack-memory"], "plain"),
        (tr('守卫与提醒 Hooks', 'Guard hooks and nudges'), [tr('三端守卫 · 连读达 25 次提醒一次', 'Three guard integrations · one nudge per streak')], "plain"),
        (tr('私有目录 $RSTACK_HOME', 'Private $RSTACK_HOME'), [tr('模型路由配置 · 派发台账 · 私有记忆库', 'Model routing · ledger · private memory')], "record"),
    ]
    for i, (t, lines, st) in enumerate(assets):
        s.box(60 + i * 274, 122, 258, 56, t, lines, style=st, tsize=13.5)

    # 顶部闭环连接箭头（54px 走廊，留足箭头与标签呼吸间距）
    s.arrow([(218, 194), (218, 246)], GRAY, dashed=True, label=tr('读取路由与红线', 'Read routing and rules'), lpos=(218, 220))
    s.arrow([(600, 248), (600, 196)], BLUE, label=tr('发布跨端记忆', 'Publish shared memory'), lpos=(600, 220))
    s.arrow([(982, 248), (982, 196)], SAGE, label=tr('沉淀动态补丁', 'Write dynamic patches'), lpos=(982, 220))

    # 3. 中部三件套主卡片（三列网格：x = 44, 426, 808；w = 348）
    pillars = [
        dict(
            x=44, num="01", name="agent-lead", badge=tr('每次任务 · 实时', 'Per task · Live'),
            color=CLAY, soft=CLAY_SOFT,
            slogan=tr('主会话想清楚，执行者看清楚', 'Lead plans, executor gathers evidence'),
            cards=[
                (tr('七栏契约 · 后台派发', 'Seven-section brief · Background dispatch'), [tr('主会话定硬不变量与取舍；dispatch.sh', 'Lead sets invariants and trade-offs. dispatch.sh'), tr('采快照、组装通用信封，施工追加代码约束', 'captures the baseline and adds rules for implementation.')]),
                (tr('需求核验 · 整单盲审', 'Requirement verification · Blind review'), [tr('主管核对需求、硬不变量与验收结果', 'Lead checks requirements, invariants and test evidence.'), tr('高风险改动派整单盲审，主管裁决意见', 'Risky changes get whole-diff review and adjudication.')]),
                (tr('默认记账 · 按 Lead 归因', 'Default ledger · Results by Lead'), [tr('ledger.py 记录 Lead、执行模型和评定', 'ledger.py records Lead, executor and scores.'), tr('analytics.py 离线分析委派效果和效率', 'analytics.py reports outcomes and efficiency.')]),
            ],
            foot=tr('目标：外移约 80% 取证与执行验证的缓存读开销', 'Target: offload ~80% of evidence and test cache reads'),
        ),
        dict(
            x=426, num="02", name="agent-memory", badge=tr('每晚 03:30 · 定时', 'Nightly · 03:30'),
            color=BLUE, soft=BLUE_SOFT,
            slogan=tr('把确认过的决定变成三端共同记忆', 'Share confirmed decisions across harnesses'),
            cards=[
                (tr('三端增量收集 · 排除评测', 'Incremental collection · Skip evals'), [tr('按水位扫三端主会话，并收集 note', 'Scan main sessions by watermark and collect notes.'), tr('子代理、派发、Bot、评测与 .no-memory 目录', 'Skip subagents, delegation, bots, evals and .no-memory.')]),
                (tr('提炼与事件触发复核', 'Distill and review on events'), [tr('用原话提炼，校验操作后发布增量', 'Distill from evidence and validate operations.'), tr('增量后按报告、路径变更及日期过期复核', 'Review on reports, changed paths or expired dates.')]),
                (tr('私有 Git 事务 · 三端闭环', 'Private Git transactions · Shared access'), [tr('全局约定 > 仓库现状 > 原生记忆 > 全局记忆；', 'Global rules > repo state > native > global memory.'), tr('find 多词/别名检索，report 回流，双轨 revert', 'find supports multiple words and aliases. report and revert.')]),
            ],
            foot=tr('目标：换 Agent 或新开会话不再丢历史拍板与坐标', 'Keep decisions and locations across agents and sessions'),
        ),
        dict(
            x=808, num="03", name="agent-retro", badge=tr('每周一次 · 进化', 'Weekly · Review'),
            color=SAGE, soft=SAGE_SOFT,
            slogan=tr('怪环境不怪模型，把失误变成资产', 'Fix the environment when mistakes recur'),
            cards=[
                (tr('全量扫描 · 委派与技能盘点', 'Scan sessions · Audit delegation and skills'), [tr('人工判读短消息，检查高成本流程与技能信号', 'Triage short messages, costly flows and skill signals.'), tr('汇总委派一次通过率、外移占比与长读漏派', 'Measure first-pass rate, offload and missed delegation.')]),
                (tr('拐点四问卡 · 动态补丁优先', 'Four questions · Prefer dynamic patches'), [tr('回看偏离那一刻窗口（缺/脏信息、假信号），', 'Inspect missing, noisy or false signals at the turning point.'), tr('分诊感知 / 动作 / 反馈层，优先落脚本与 Hook', 'Triage perception, action or feedback. Prefer scripts and hooks.')]),
                (tr('按层验收 · 下期回填', 'Verify by tier and follow up'), [tr('脚本、守卫和台账用确定性测试', 'Test scripts, guards and ledger behavior with fixtures.'), tr('高风险规则定向回放，归档验收证据', 'Replay high-risk rules selectively and archive evidence.')]),
            ],
            foot=tr('目标：同样的错不靠人提醒第二次，环境每周自愈', 'Prevent repeat mistakes without another user correction'),
        ),
    ]

    for p in pillars:
        px, col, soft = p["x"], p["color"], p["soft"]
        s.add(f'<rect x="{s.x(px)}" y="248" width="{s.x(348)}" height="354" rx="12" fill="#FFFFFF" stroke="{col}" stroke-width="1.8"/>')
        s.add(f'<rect x="{s.x(px + 16)}" y="264" width="{s.x(28)}" height="22" rx="11" fill="{soft}"/>')
        s.text(px + 30, 279, p["num"], 11.5, col, 700, "middle")
        s.text(px + 52, 281, p["name"], 18, INK, 700)
        bw = s.label_width(p["badge"], 10.5) + 18
        bx = px + 348 - bw - 16
        s.add(f'<rect x="{s.x(bx)}" y="264" width="{s.x(bw)}" height="22" rx="11" fill="{soft}"/>')
        s.text(bx + bw / 2, 279, p["badge"], 10.5, col, 600, "middle")
        s.text(px + 16, 306, p["slogan"], 13, col, 700)

        for idx, (ct, clines) in enumerate(p["cards"]):
            cy = 322 + idx * 80
            s.box(px + 16, cy, 316, 70, ct, clines, style="plain", tsize=14)
        s.text(px + 16, 584, p["foot"], 11.5, MUTED, 500)

    # 4. 底部运行期原始事实流（54px 走廊）
    s.arrow([(218, 602), (218, 654)], CLAY, label=tr('落盘台账与产物', 'Write ledger and artifacts'), lpos=(218, 628))
    s.arrow([(600, 656), (600, 604)], BLUE, label=tr('按水位增量读', 'Read from watermark'), lpos=(600, 628))
    s.arrow([(982, 656), (982, 604)], SAGE, label=tr('按周窗口扫描', 'Scan weekly window'), lpos=(982, 628))

    s.add(f'<rect x="{s.x(44)}" y="656" width="{s.x(1112)}" height="44" rx="10" fill="#F0EDE5" stroke="#E4DFD4" stroke-width="1.2"/>')
    s.text(600, 683, tr('运行期事实底座：三端主会话记录  ·  派发台账 records.jsonl & 产物事件  ·  rstack-memory note 便条  ·  Hook 命中日志', 'Runtime evidence: main sessions · delegation records.jsonl and run events · rstack-memory notes · hook matches'),
           12.5, INK, 600, "middle")

    # 5. 底部三条核心原则（与上方三列主卡片严格对齐：x = 44, 426, 808；w = 348）
    principles = [
        (tr('分工 · 省在缓存读', 'Division of work · Reduce cache reads'), [tr('取证与执行验证外移，主会话只留给思考与裁决', 'Delegate evidence and testing so the Lead can plan and decide.')]),
        (tr('落地 · 动态补丁优先', 'Implementation · Prefer dynamic patches'), [tr('能用 Hook 拦截或脚本自动采集，不赌静态文档', 'Guard with hooks and collect with scripts where possible.')]),
        (tr('边界 · 公开机制与私有数据分离', 'Boundary · Public mechanisms, private data'), [tr('仓库只放通用框架并脱敏检查，数据只留本机', 'Sanitize shared framework files. Keep private data local.')]),
    ]
    for i, (pt, plines) in enumerate(principles):
        s.box(44 + i * 382, 718, 348, 60, pt, plines, style="plain", tsize=13.5)

    return s.render(border=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lang", choices=("en", "zh", "all"), default="all")
    parser.add_argument(
        "--out", type=Path,
        help="output directory (default: docs/ for all/en, docs/zh/ for zh)",
    )
    parser.add_argument("out_dir", nargs="?", type=Path, help="legacy output directory")
    args = parser.parse_args()
    if args.out is not None and args.out_dir is not None:
        parser.error("use either --out or the positional directory")
    docs = Path(__file__).resolve().parent
    base = args.out or args.out_dir or docs
    languages = ("en", "zh") if args.lang == "all" else (args.lang,)
    diagrams = {
        "overview": rstack_overview,
        "agent-lead": agent_lead,
        "agent-retro": agent_retro,
        "agent-memory": agent_memory,
    }
    for lang in languages:
        out = base
        if lang == "zh" and (args.lang == "all" or (args.out is None and args.out_dir is None)):
            out /= "zh"
        out.mkdir(parents=True, exist_ok=True)
        for name, diagram in diagrams.items():
            (out / f"{name}.svg").write_text(diagram(lang), encoding="utf-8")


if __name__ == "__main__":
    main()
