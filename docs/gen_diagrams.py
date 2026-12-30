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
    s.box(40, 196, 140, 72, tr('读多了提醒', 'Read-only nudge'), [tr('连读 25 次提醒', 'Nudge at 25 reads'), tr('50 次起升级', 'Escalate from 50')], style="plain")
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
    s.box(365, 212, 281, 62, tr('侦察 · 施工', 'Recon · Implementation'), [tr('dispatch.sh 后台派发（默认 Codex）', 'dispatch.sh · default: Codex')], num="03")
    s.box(748, 212, 198, 62, tr('盲审 · 评审 · 评估', 'Review · Design · Eval'), [tr('高档只读 · 异构模型族', 'High-effort · cross-family')], tsize=13.5)
    # 自迭代
    s.group(200, 324, 760, 112, tr('自迭代 · 越用越准', 'Iteration · Improve with use'), GRAY,
            label_offset=144 if lang == "en" else 12)
    s.box(216, 350, 216, 66, tr('调整', 'Adjust'), [tr('契约模板 · 模型路由 · 阈值', 'Brief template · routing · thresholds')], style="plain")
    s.box(468, 350, 216, 66, tr('复盘', 'Retrospect'), ["stats --by-lead · agent-retro"], style="plain")
    s.box(720, 350, 216, 66, tr('记账', 'Record'), [tr('自动记 Lead，note 记结论归因', 'Auto-log Lead. note: verdict and cause')], style="plain")

    s.arrow([(180, 99), (214, 99)])
    s.arrow([(348, 101), (363, 101)])
    s.arrow([(646, 101), (661, 101)])
    s.arrow([(795, 101), (810, 101)])
    s.arrow([(180, 232), (196, 232), (196, 120), (214, 120)], GRAY, dashed=True, label=tr('提醒', 'Nudge'), lpos=(196, 176))
    s.arrow([(430, 134), (430, 210)], label=tr('契约', 'Brief'), lpos=(430, 172))
    s.arrow([(580, 212), (580, 136)], label=tr('结论 / 代码', 'Findings / code'), lpos=(580, 172))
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

    s = SVG(1000, 962, tr('agent-retro：每周复盘，把 agent 的错误变成环境资产', 'agent-retro: Weekly review turns mistakes into improvements to the environment'), x_scale=1.3 if lang == "en" else 1)
    # 输入
    s.group(38, 45, 180, 270, tr('输入 · 本机会话记录', 'Inputs · Local session logs'), GRAY)
    for i, (t, a) in enumerate([(tr('agy 会话', 'agy sessions'), tr('排除子代理会话', 'Exclude subagents')), ("Codex / Claude Code", tr('所有仓库与 worktree', 'All repos and worktrees')),
                                (tr('委派台账', 'Delegation ledger'), tr('台账与每次派发产物', 'Ledger and run artifacts')), (tr('上期记录', 'Prior review'), tr('retro.md · 待验证改动', 'retro.md · pending checks'))]):
        s.box(52, 64 + i * 61, 152, 54, t, [a], style="input", tsize=14)
    # 循环
    s.group(244, 45, 506, 270, tr('每周复盘循环', 'Weekly retrospective cycle'))
    W, H = 112, 80
    X = [258, 382, 506, 630]
    row1 = [("01", tr('回填上期', 'Assess'), [tr('判定上期改动', 'Prior changes'), tr('有效或无效', 'Effective or not')]),
            ("02", tr('收集数据', 'Collect'), [tr('scan.py 跑指标', 'scan.py metrics'), tr('人工判读介入', 'Classify manually')]),
            ("03", tr('找失败点', 'Failures'), [tr('介入、无效震荡', 'Interventions, loops'), tr('高频高成本流程', 'Costly workflows')]),
            ("04", tr('拐点归因', 'Trace'), [tr('turn.py 看轨迹', 'turn.py trace'), tr('填四问卡', 'Four questions')])]
    row2 = [("05", tr('分诊选药', 'Triage'), tr(['感知 · 动作 · 反馈', '动态补丁优先'], ['Perception / action', 'Feedback · dynamic']), None),
            ("06", tr('确认', 'Approve'), [tr('每期 ≤5 条补丁', 'Up to 5 patches'), tr('逐条采纳或驳回', 'Accept or reject')], tr('人拍板', 'Human approval')),
            ("07", tr('落地验证', 'Test'), [tr('改技能仓库', 'Edit skill repo'), tr('回放题重放', 'Run replays')], None),
            ("08", tr('记账汇报', 'Record'), ["retro.md", tr('台账 · 指标', 'Ledger · metrics')], None)]
    for x, (n, t, l) in zip(X, row1):
        s.box(x, 72, W, H, t, l, num=n, tsize=14)
    for x, (n, t, l, b) in zip(reversed(X), row2):
        s.box(x, 214, W, H, t, l, num=n, badge=b, tsize=14)
    s.arrow([(218, 112), (256, 112)], GRAY)
    for a, b in zip(X, X[1:]):
        s.arrow([(a + W, 112), (b - 2, 112)])
        s.arrow([(b, 254), (a + W + 2, 254)])
    s.arrow([(686, 152), (686, 212)])
    s.arrow([(314, 214), (314, 154)], dashed=True, label=tr('下周回填', 'Next review'), lpos=(314, 184))
    # 产出
    s.group(776, 45, 186, 270, tr('产出 · 环境资产', 'Outputs · Environment'), GRAY)
    for i, (t, a) in enumerate([(tr('hook 拦截', 'Guard hooks'), tr('反馈层 · 走错当场提示', 'Feedback · flag mistakes')), (tr('脚本 / 工具', 'Scripts / tools'), tr('动作层 · 多步连招封装', 'Action · bundle steps')),
                                (tr('技能 / 全局约定', 'Skills / global rules'), tr('感知层 · 入口和规则', 'Perception · entry points')), (tr('记忆', 'Memory'), tr('事实、坐标 · 定期体检', 'Facts, locations · review'))]):
        s.box(790, 64 + i * 61, 158, 54, t, [a], style="dyn", tsize=14)
    s.arrow([(750, 180), (774, 180)], GRAY)

    # 事实源
    s.group(38, 356, 180, 262, tr('事实源 · 个人复盘目录', 'Evidence · Private review'), GRAY)
    for i, (t, a) in enumerate([("metrics.jsonl", tr('每期指标，跨期比率', 'Period metrics and rates')), ("ledger/changes.md", tr('改动一行，下期回填', 'One line, assess next time')),
                                (tr('replays/ 回放题', 'replays/ tasks'), tr('只读题 + 标准结论', 'Read-only with answers')), ("retro.md", tr('发现、决定、驳回理由', 'Findings and decisions'))]):
        s.box(52, 374 + i * 59, 152, 52, t, [a], style="record", tsize=13.5)
    s.arrow([(314, 294), (314, 334), (204, 334), (204, 354)], GRAY, label=tr('写入', 'Write'), lpos=(262, 334))
    # 图例
    for i, (st, t) in enumerate([("step", tr('循环步骤 / 问题分层', 'Cycle step / issue layer')), ("dyn", tr('动态补丁、沉淀资产', 'Dynamic patch / asset')),
                                 ("static", tr('静态补丁', 'Static patch')), ("record", tr('记录 / 台账', 'Record / ledger'))]):
        y = 638 + i * 20
        c = STYLES[st]
        dash = f' stroke-dasharray="{c["dash"]}"' if c["dash"] else ""
        s.add(f'<rect x="{s.x(40)}" y="{y}" width="{s.x(26)}" height="13" rx="3" fill="{c["fill"]}" stroke="{c["stroke"]}" '
              f'stroke-width="{c["sw"]}"{dash}/>')
        s.text(74, y + 11, t, 11.5, MUTED)

    # 展开
    s.group(244, 356, 718, 362, tr('03–05 展开 · 问题怎么变成补丁', '03–05 · From failure to patch'))
    s.group(256, 384, 150, 318, tr('失败点（介入即失败）', 'Failures (interventions)'), GRAY)
    for i, (t, a) in enumerate([(tr('用户纠正', 'User corrections'), tr('做错了，人来改', 'User fixes a mistake')), (tr('追问进度、卡顿', 'Progress checks'), tr('过程看不见', 'Work is hard to see')),
                                (tr('空确认', 'Empty asks'), tr('不该停却停下来问', 'Needless confirmation')), (tr('自我更正、震荡', 'Self-fixes / loops'), tr('同类调用反复失败', 'Repeated tool failures')),
                                (tr('高频高成本流程', 'Costly workflows'), tr('没出错但步数多', 'Too many steps'))]):
        s.box(266, 402 + i * 58, 130, 52, t, [a], style="input", tsize=13)
    s.box(422, 472, 152, 150, tr('拐点四问卡', 'Four questions'), [tr('看拐点那一刻的窗口', 'Inspect the turning point'), tr('缺信息 · 脏信息 · 假信号', 'Missing, noisy or false signals'), tr('现象：做了 A，期望 B', 'Symptom: A, expected B'),
                                         tr('归因：缺了或多了什么', 'Cause: missing or excess?'), tr('下沉：哪个组件该喂信号', 'Component: who signals?'), tr('验收：不靠人也能收敛', 'Check: converges unaided?')],
          style="plain", num="04", tsize=14)
    s.arrow([(406, 547), (420, 547)], GRAY)
    s.text(592, 400, tr('分层 · 症状', 'Layer · Symptoms'), 12, MUTED, 700)
    s.text(720, 400, tr('动态补丁 · 优先', 'Dynamic first'), 12, MUTED, 700)
    s.text(848, 400, tr('静态补丁 · 兜底', 'Static fallback'), 12, MUTED, 700)
    layers = [(tr('感知层', 'Perception'), [tr('找不到规则和入口', 'Rules hard to find'), tr('被噪音淹没', 'Noise hides signal')], tr('前置检查脚本', 'Preflight script'), [tr('一次输出关键事实', 'Output key facts'), tr('截断和过滤输出', 'Clip and filter output')],
               tr('入口与约定', 'Entry points'), [tr('技能描述', 'Skill descriptions'), tr('全局约定', 'Global rules')]),
              (tr('动作层', 'Action'), [tr('工具不会用', 'Tool usage unclear'), tr('多步连招繁琐', 'Too many steps')], tr('封装成脚本', 'Wrap in a script'), [tr('多步变一条命令', 'One command'), tr('收紧参数', 'Restrict arguments')],
               tr('已验证写法', 'Tested forms'), [tr('CLI 速查技能', 'CLI quick reference'), tr('已验证参数组合', 'Tested arguments')]),
              (tr('反馈层', 'Feedback'), [tr('走错了自己不知道', 'Mistakes go unseen'), tr('报错看不懂', 'Confusing errors')], tr('hook 拦截', 'Guard hook'), [tr('执行前拦下', 'Block before running'), tr('报错附修复提示', 'Point to a fix')],
               tr('经验记忆', 'Memory'), ["feedback /", tr('reference 记忆', 'reference memory')])]
    for i, (a, al, b, bl, c, cl) in enumerate(layers):
        y = 412 + i * 92
        s.box(592, y, 118, 74, a, al, style="step", tsize=14)
        s.box(720, y, 118, 74, b, bl, style="dyn", tsize=14)
        s.box(848, y, 104, 74, c, cl, style="static", tsize=14)
        s.arrow([(710, y + 37), (718, y + 37)])
        s.arrow([(838, y + 37), (846, y + 37)], GRAY)
        s.arrow([(582, y + 37), (590, y + 37)], GRAY)
    s.arrow([(574, 547), (582, 547)], GRAY, head=False)
    s.arrow([(582, 449), (582, 633)], GRAY, head=False)
    if lang == "en":
        s.text(952, 703, "Guard hooks on all three, cross-harness scripts, and static patches last.", 11, MUTED, anchor="end")
    else:
        s.text(592, 703, '三端用命令守卫 hook（agy/Claude 含提醒），跨端用脚本，最后静态补丁', 11, MUTED)
    s.arrow([(686, 294), (686, 354)], GRAY, label=tr('展开', 'Details'), lpos=(686, 326))

    # 指标
    s.group(38, 744, 924, 200, tr('02 观测指标 · 跨期比比率', '02 Metrics · Compare rates across periods'))
    metrics = [(tr('纠正类介入 / 百条', 'Corrections / 100'), [tr('用户纠正 agent', 'User corrects agent'), tr('人工判读，正则预标', 'Regex flags, human checks')], 1),
               (tr('追问进度 / 百条', 'Progress asks / 100'), [tr('用户追问进度、卡顿', 'User asks about delays'), tr('过程看不见的信号', 'Work is hard to see')], 1),
               (tr('空确认 / 百条', 'Empty asks / 100'), [tr('agent 停下来问', 'Agent stops to ask'), tr('用户只回「好的」', 'User just says OK')], 1),
               (tr('自我更正 / 千次', 'Self-corrections / 1k'), [tr('agent 收回结论', 'Agent retracts a claim'), tr('先核实再下结论', 'Verify first')], 1),
               (tr('查 --help / 千次', '--help lookups / 1k'), [tr('速查技能的覆盖度', 'Quick reference coverage'), tr('高频的补进速查', 'Add frequent lookups')], 1),
               (tr('工具报错 / 千次', 'Tool errors / 1k'), [tr('按 error_kinds 细分', 'Group by error_kinds'), tr('参数 / 过期 / 超时', 'Args / stale / timeout')], 1),
               (tr('被拦 / 千次', 'Blocks / 1k'), [tr('权限拒绝、安全检查', 'Permissions and safety'), tr('沙箱与 hook 拦截', 'Sandbox and hooks')], 1),
               (tr('高频流程 flows', 'Frequent workflows'), [tr('实例数、平均步数', 'Count and mean steps'), tr('专用工具采用率', 'Tool adoption')], 0),
               (tr('hook 命中', 'Hook matches'), [tr('命中与豁免，先自测', 'Hits, overrides, selftests'), tr('3 期零命中提议删', 'Review after 3 no-hit cycles')], 0),
               (tr('委派与技能', 'Delegation and skills'), [tr('一次通过、外移与漏派', 'Pass, offload, missed runs'), tr('各技能按会话触发盘点', 'Skill use by session')], 0),
               (tr('回放通过率', 'Replay pass rate'), [tr('无提示新会话做对没', 'Fresh session, no hints'), tr('模型裁判 + 人工复核', 'Model judge and human')], 0),
               (tr('记忆体检', 'Memory review'), [tr('超长、过期、矛盾', 'Long, stale, conflicting'), tr('索引大小前后对比', 'Compare index sizes')], 0)]
    for i, (t, l, rate) in enumerate(metrics):
        x = 52 + (i % 6) * 151
        y = 764 + (i // 6) * 78
        s.box(x, y, 141, 70, t, l, style="step" if rate else "plain", tsize=13.5)
    s.text(52, 932, tr('百条 = 每百条用户消息，千次 = 每千次工具调用；会话量每期差很多，跨期只比比率；介入类以人工判读为准', '100 = user messages. 1k = tool calls. Compare rates because volume varies. Classify interventions manually.'),
           11, MUTED)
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
             ("03", tr('整理', 'Merge'), [tr('晚说为准·逐条回执', 'Latest wins, log each'), tr('漏答入队重试', 'Retry no receipt'), tr('评测候选 skip', 'Skip eval candidates')], "codex"),
             ("04", tr('发布', 'Publish'), [tr('逐条校验·原子提交', 'Validate, commit'), tr('增量与复核分批', 'Separate review'), tr('双轨 revert', 'Two revert paths')], tr('程序', 'Script'))]
    for x, (n, t, l, b) in zip(X, steps):
        s.box(x, 72, W, H, t, l, num=n, badge=b, tsize=14)
    s.arrow([(218, 117), (244, 117)], GRAY)
    for a, b in zip(X, X[1:]):
        s.arrow([(a + W, 117), (b - 2, 117)])
    s.box(246, 200, 118, 70, tr('触发', 'Trigger'), [tr('每晚 systemd', 'Nightly systemd'), "--until · --no-review"], style="input", tsize=14)
    s.box(374, 200, 246, 70, tr('增量后 · 存量复核 review', 'Review after increment'), [tr('0-token 门控：report / 仓变 / 7天轮转', '0-token gate: report / repo change / 7 days'), tr('白名单取证 → 只读体检，写 review-state', 'Allowlisted evidence, read-only review, log state')],
          style="blue", badge="codex", tsize=13.5)
    s.box(630, 200, 118, 70, tr('运行记录', 'Run records'), [tr('log/ 统计与复核', 'log/ stats and review'), tr('反复失误交复盘', 'Send repeats to retro')], style="record", tsize=14)
    s.arrow([(305, 198), (305, 164)], GRAY, dashed=True)
    s.arrow([(620, 235), (628, 235)], BLUE)
    s.arrow([(689, 162), (689, 198)], GRAY)
    # 记忆库
    s.group(786, 45, 176, 270, tr('记忆库 · 私有 git', 'Memory · Private Git'), GRAY)
    for i, (t, a) in enumerate([("MEMORY.md", tr('全局条目 + 项目入口', 'Global and project links')), ("global/", tr('跨项目的条目', 'Cross-project entries')),
                                (tr('projects/<仓库>/', 'projects/<repo>/'), tr('项目索引与条目', 'Project index and entries')), (".state/", tr('水位、重试、复核态', 'Watermarks, retries, review'))]):
        s.box(798, 64 + i * 61, 152, 54, t, [a], style="record", tsize=14)
    s.arrow([(748, 117), (796, 117)])

    # 使用
    s.group(38, 350, 924, 114, tr('使用 · 三家共用一份全局约定', 'Usage · Shared global instructions'),
            label_offset=108 if lang == "en" else 12)
    for i, (t, a, b) in enumerate([("agy", tr('GEMINI.md 全局约定', 'GEMINI.md rules'), tr('放行 note/find/report', 'Allow note/find/report')),
                                   ("Codex", tr('AGENTS.md 全局约定', 'AGENTS.md rules'), tr('便条目录可写', 'Writable inbox')),
                                   ("Claude Code", tr('CLAUDE.md 全局约定', 'CLAUDE.md rules'), tr('agent-memory 技能', 'agent-memory skill'))]):
        s.box(52 + i * 162, 374, 150, 70, t, [a, b], style="dyn", tsize=14)
    s.box(538, 374, 200, 70, "find · note · report", [tr('find 多词/作用域/待核实', 'find: words, scope, unverified'), tr('note 记便条 · report 纠错', 'note: record · report: correct')], tsize=14)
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
        (tr('守卫与提醒 Hooks', 'Guard hooks and nudges'), [tr('高危命令拦截 · 连读 25/50 次分级提醒', 'Guard commands · nudge at 25 / 50 reads')], "plain"),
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
                (tr('七栏契约 · 后台派发', 'Seven-section brief · Background dispatch'), [tr('主会话定硬不变量与取舍；dispatch.sh', 'Lead sets invariants and trade-offs. dispatch.sh'), tr('采快照、拼信封红线，后台派独立会话执行', 'captures the baseline and rules, then launches a session.')]),
                (tr('需求核验 · 整单盲审', 'Requirement verification · Blind review'), [tr('主管核对需求、硬不变量与验收结果', 'Lead checks requirements, invariants and test evidence.'), tr('高风险改动派整单盲审，主管裁决意见', 'Risky changes get whole-diff review and adjudication.')]),
                (tr('默认记账 · 按 Lead 归因', 'Default ledger · Results by Lead'), [tr('自动记当前 Lead 与执行模型，复核记一次', 'Log Lead and executor models. At verification, record'), tr('通过、手修与契约缺口（scope / fact…）', 'first pass, manual fixes and gaps (scope, fact, etc.).')]),
            ],
            foot=tr('目标：外移约 80% 取证与执行验证的缓存读开销', 'Target: offload ~80% of evidence and test cache reads'),
        ),
        dict(
            x=426, num="02", name="agent-memory", badge=tr('每晚 03:30 · 定时', 'Nightly · 03:30'),
            color=BLUE, soft=BLUE_SOFT,
            slogan=tr('把确认过的决定变成三端共同记忆', 'Share confirmed decisions across harnesses'),
            cards=[
                (tr('三端增量收集 · 排除评测', 'Incremental collection · Skip evals'), [tr('按水位扫三端主会话、note 与 report；排除', 'Read main sessions, notes and reports by watermark.'), tr('子代理、派发、Bot、评测与 .no-memory 目录', 'Skip subagents, delegation, bots, evals and .no-memory.')]),
                (tr('原话提炼 · 候选不漏 · 存量复核', 'Quotes · Candidate retries · Review'), [tr('带原话证据与候选级重试；增量后 0-token', 'Retain quotes and retry candidates. A zero-token gate'), tr('门控体检漂移，白名单取证写待核实状态', 'starts allowlisted drift checks and flags entries to verify.')]),
                (tr('私有 Git 事务 · 三端闭环', 'Private Git transactions · Shared access'), [tr('全局约定 > 仓库现状 > 原生记忆 > 全局记忆；', 'Global rules > repo state > native > global memory.'), tr('find 多词/别名检索，report 回流，双轨 revert', 'find supports multiple words and aliases. report and revert.')]),
            ],
            foot=tr('目标：换 Agent 或新开会话不再丢历史拍板与坐标', 'Keep decisions and locations across agents and sessions'),
        ),
        dict(
            x=808, num="03", name="agent-retro", badge=tr('每周一次 · 进化', 'Weekly · Review'),
            color=SAGE, soft=SAGE_SOFT,
            slogan=tr('怪环境不怪模型，把失误变成资产', 'Fix the environment when mistakes recur'),
            cards=[
                (tr('全量扫描 · 委派与技能盘点', 'Scan sessions · Audit delegation and skills'), [tr('扫介入率、高成本流程、技能触发候选，', 'Count interventions, costly workflows and skill usage.'), tr('汇总委派一次通过率、外移占比与长读漏派', 'Measure first-pass rate, offload and missed delegation.')]),
                (tr('拐点四问卡 · 动态补丁优先', 'Four questions · Prefer dynamic patches'), [tr('回看偏离那一刻窗口（缺/脏信息、假信号），', 'Inspect missing, noisy or false signals at the turning point.'), tr('分诊感知 / 动作 / 反馈层，优先落脚本与 Hook', 'Triage perception, action or feedback. Prefer scripts and hooks.')]),
                (tr('只读回放验收 · 自评估闭环', 'Read-only replays · Review effectiveness'), [tr('每条补丁配无提示回放题验证，下期回填；', 'Test each patch with a no-hint replay and assess next week.'), tr('每两期评估复盘本身，零命中规则自动淘汰', 'Review the process every two cycles. Drop unused rules.')]),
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
