#!/usr/bin/env python3
"""生成 README 里的设计框架图（SVG）。改文字或布局后重跑：python3 docs/gen_diagrams.py [输出目录，默认 docs/]"""
import sys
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
    """粗估文字宽度：CJK 按 1em，其余按 0.56em。"""
    return sum(size if ord(c) > 0x2E80 else size * 0.56 for c in s)


class SVG:
    def __init__(self, w, h, title):
        self.w, self.h, self.title, self.out = w, h, title, []

    def add(self, s):
        self.out.append(s)

    def text(self, x, y, s, size=12, color=INK, weight=400, anchor="start"):
        self.add(f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" font-weight="{weight}" '
                 f'text-anchor="{anchor}">{escape(s)}</text>')

    def group(self, x, y, w, h, label, color=CLAY, lw=None):
        dash = "6 5"
        self.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="none" stroke="{color}" '
                 f'stroke-width="1.3" stroke-dasharray="{dash}"/>')
        width = (lw or tw(label, 13)) + 22
        self.add(f'<rect x="{x + 12}" y="{y - 9}" width="{width}" height="18" fill="{BG}"/>')
        self.text(x + 23, y + 5, label, 13, color, 700)

    def box(self, x, y, w, h, title, lines=(), style="step", num=None, badge=None, tsize=15):
        st = STYLES[style]
        dash = f' stroke-dasharray="{st["dash"]}"' if st["dash"] else ""
        self.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{st["fill"]}" '
                 f'stroke="{st["stroke"]}" stroke-width="{st["sw"]}"{dash}/>')
        tx = x + 13
        ty = y + 23 if lines else y + h / 2 + 5
        if num:
            self.add(f'<rect x="{tx}" y="{ty - 14}" width="24" height="19" rx="9.5" fill="{CLAY_SOFT}"/>')
            self.text(tx + 12, ty, num, 11, CLAY, 700, "middle")
            tx += 32
        self.text(tx, ty, title, tsize, INK, 700)
        if badge:
            bw = tw(badge, 10) + 14
            bx = x + w - bw - 8
            self.add(f'<rect x="{bx}" y="{y - 9}" width="{bw}" height="18" rx="9" fill="#EAF1F8" '
                     f'stroke="#7FA3C6" stroke-width="1"/>')
            self.text(bx + bw / 2, y + 4, badge, 10, "#4D7AA6", 600, "middle")
        for i, line in enumerate(lines):
            self.text(x + 13, ty + 21 + i * 16, line, 11, MUTED)

    def arrow(self, pts, color=CLAY, dashed=False, label=None, lpos=None, head=True):
        d = "M" + " L".join(f"{a},{b}" for a, b in pts)
        ak = {CLAY: "c", SAGE: "s", BLUE: "b"}.get(color, "g")
        mk = f' marker-end="url(#ah-{ak})"' if head else ""
        da = ' stroke-dasharray="4 4"' if dashed else ""
        self.add(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.5"{da}{mk}/>')
        if label:
            lx, ly = lpos
            wl = tw(label, 11) + 12
            self.add(f'<rect x="{lx - wl / 2}" y="{ly - 10}" width="{wl}" height="16" rx="4" fill="{BG}"/>')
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


def agent_lead():
    s = SVG(1000, 650, "agent-lead：主会话当 Lead，契约派发与异构评审")
    # 左侧入口
    s.box(40, 78, 140, 42, "新任务", style="plain")
    s.box(40, 196, 140, 72, "读多了提醒", ["连续 25 次只读", "hook 或自检兜底"], style="plain")
    # 主会话 Lead
    s.group(200, 44, 760, 112, "主会话（Lead：Claude / agy / Codex）· 想清楚")
    W, H, Y = 166, 66, 68
    xs = [216, 404, 600, 780]
    s.box(xs[0], Y, W, H, "判断", ["派不派、派哪一步"], num="01")
    s.box(xs[1], Y, W, H, "写契约", ["几行到十几行，只写任务本身"], num="02")
    s.box(xs[2], Y, W, H, "复核", ["先读契约缺口，抽查证据"], num="04")
    s.box(xs[3], Y, W, H, "拍板 · 交付", ["取舍和用户定，对外写我做"], num="05")
    # 执行者：默认 codex 侦察施工审查，异构模型族做方案评审
    s.group(200, 188, 760, 104, "执行与独立视角 · 看清楚", GRAY)
    s.box(404, 212, 322, 62, "侦察 · 施工 · 审查", ["dispatch.sh 后台派发（默认 codex）；审查只读"], num="03")
    s.box(764, 212, 182, 62, "方案评审", ["自动选与 Lead 异构的模型族"])
    # 自迭代
    s.group(200, 324, 760, 112, "自迭代 · 越用越准", GRAY)
    s.box(216, 350, 216, 66, "调整", ["契约模板 · 模型路由 · 阈值"], style="plain")
    s.box(468, 350, 216, 66, "复盘", ["stats --by-lead · agent-retro"], style="plain")
    s.box(720, 350, 216, 66, "记账", ["自动记 Lead，note 记结论归因"], style="plain")

    s.arrow([(180, 99), (214, 99)])
    s.arrow([(382, 101), (402, 101)])
    s.arrow([(766, 101), (778, 101)])
    s.arrow([(180, 232), (196, 232), (196, 120), (214, 120)], GRAY, dashed=True, label="提醒", lpos=(196, 176))
    s.arrow([(487, 134), (487, 210)], label="契约", lpos=(487, 172))
    s.arrow([(680, 212), (680, 136)], label="结论 / 代码", lpos=(680, 172))
    s.arrow([(330, 350), (330, 136)], GRAY, dashed=True, label="改进", lpos=(330, 306))
    s.arrow([(800, 134), (800, 210)], label="方案", lpos=(800, 172))
    s.arrow([(900, 212), (900, 136)], label="意见 · 我裁决", lpos=(900, 172))
    s.arrow([(744, 134), (744, 348)], GRAY, label="每轮", lpos=(744, 306))
    s.arrow([(720, 383), (686, 383)], GRAY)
    s.arrow([(468, 383), (434, 383)], GRAY)

    # 契约七栏
    s.group(40, 470, 920, 160, "契约 · 执行者按字面执行，每栏语义固定")
    cols = [("硬不变量", "核实过的规则", "对不上必停"),
            ("行为范围", "写行为和起点", "不写文件清单"),
            ("未决口径", "没拍板的取舍", "能问先问"),
            ("待核假设", "没亲手验证的", "动手前只读核"),
            ("业务风险", "红线与本次", "放行的写操作"),
            ("现场自决", "编号、命名等", "机械事实它定"),
            ("已知", "核实过的事实", "附来源和 id")]
    cw, gap = 118, 10
    for i, (t, a, b) in enumerate(cols):
        s.box(56 + i * (cw + gap), 494, cw, 70, t, [a, b], style="step" if i in (0, 3) else "plain", tsize=14)
    s.text(56, 590, "返工归因 cause：brief 契约 · env 环境 · capability 能力 · right_stop 本该停", 11.5, MUTED)
    s.text(56, 610, "契约缺口 gap：scope 范围画窄 · undecided 口径未定 · fact 事实写错 · external 外部行为不清 · conflict 约束冲突",
           11.5, MUTED)
    return s.render()


def agent_retro():
    s = SVG(1000, 962, "agent-retro：每周复盘，把 agent 的错误变成环境资产")
    # 输入
    s.group(38, 45, 180, 270, "输入 · 本机会话记录", GRAY)
    for i, (t, a) in enumerate([("Claude / Codex", "所有仓库与 worktree"), ("agy 会话", "排除子代理会话"),
                                ("委派台账", "台账与每次派发产物"), ("上期记录", "retro.md · 待验证改动")]):
        s.box(52, 64 + i * 61, 152, 54, t, [a], style="input", tsize=14)
    # 循环
    s.group(244, 45, 506, 270, "每周复盘循环")
    W, H = 112, 80
    X = [258, 382, 506, 630]
    row1 = [("01", "回填上期", ["判定上期改动", "有效或无效"]),
            ("02", "收集数据", ["scan.py 跑指标", "人工判读介入"]),
            ("03", "找失败点", ["介入、无效震荡", "高频高成本流程"]),
            ("04", "拐点归因", ["turn.py 看轨迹", "填四问卡"])]
    row2 = [("05", "分诊选药", ["感知 · 动作 · 反馈", "动态补丁优先"], None),
            ("06", "确认", ["每期 ≤5 条补丁", "逐条采纳或驳回"], "人拍板"),
            ("07", "落地验证", ["改技能仓库", "回放题重放"], None),
            ("08", "记账汇报", ["retro.md", "台账 · 指标"], None)]
    for x, (n, t, l) in zip(X, row1):
        s.box(x, 72, W, H, t, l, num=n, tsize=14)
    for x, (n, t, l, b) in zip(reversed(X), row2):
        s.box(x, 214, W, H, t, l, num=n, badge=b, tsize=14)
    s.arrow([(218, 112), (256, 112)], GRAY)
    for a, b in zip(X, X[1:]):
        s.arrow([(a + W, 112), (b - 2, 112)])
        s.arrow([(b, 254), (a + W + 2, 254)])
    s.arrow([(686, 152), (686, 212)])
    s.arrow([(314, 214), (314, 154)], dashed=True, label="下周回填", lpos=(314, 184))
    # 产出
    s.group(776, 45, 186, 270, "产出 · 环境资产", GRAY)
    for i, (t, a) in enumerate([("hook 拦截", "反馈层 · 走错当场提示"), ("脚本 / 工具", "动作层 · 多步连招封装"),
                                ("技能 / 全局约定", "感知层 · 入口和规则"), ("记忆", "事实、坐标 · 定期体检")]):
        s.box(790, 64 + i * 61, 158, 54, t, [a], style="dyn", tsize=14)
    s.arrow([(750, 180), (774, 180)], GRAY)

    # 事实源
    s.group(38, 356, 180, 262, "事实源 · 个人复盘目录", GRAY)
    for i, (t, a) in enumerate([("metrics.jsonl", "每期指标，跨期比率"), ("ledger/changes.md", "改动一行，下期回填"),
                                ("replays/ 回放题", "只读题 + 标准结论"), ("retro.md", "发现、决定、驳回理由")]):
        s.box(52, 374 + i * 59, 152, 52, t, [a], style="record", tsize=13.5)
    s.arrow([(314, 294), (314, 334), (204, 334), (204, 354)], GRAY, label="写入", lpos=(262, 334))
    # 图例
    for i, (st, t) in enumerate([("step", "循环步骤 / 问题分层"), ("dyn", "动态补丁、沉淀资产"),
                                 ("static", "静态补丁"), ("record", "记录 / 台账")]):
        y = 638 + i * 20
        c = STYLES[st]
        dash = f' stroke-dasharray="{c["dash"]}"' if c["dash"] else ""
        s.add(f'<rect x="40" y="{y}" width="26" height="13" rx="3" fill="{c["fill"]}" stroke="{c["stroke"]}" '
              f'stroke-width="{c["sw"]}"{dash}/>')
        s.text(74, y + 11, t, 11.5, MUTED)

    # 展开
    s.group(244, 356, 718, 362, "03–05 展开 · 问题怎么变成补丁")
    s.group(256, 384, 150, 318, "失败点（介入即失败）", GRAY)
    for i, (t, a) in enumerate([("用户纠正", "做错了，人来改"), ("追问进度、卡顿", "过程看不见"),
                                ("空确认", "不该停却停下来问"), ("自我更正、震荡", "同类调用反复失败"),
                                ("高频高成本流程", "没出错但步数多")]):
        s.box(266, 402 + i * 58, 130, 52, t, [a], style="input", tsize=13)
    s.box(422, 472, 152, 150, "拐点四问卡", ["看拐点那一刻的窗口", "缺信息 · 脏信息 · 假信号", "现象：做了 A，期望 B",
                                         "归因：缺了或多了什么", "下沉：哪个组件该喂信号", "验收：不靠人也能收敛"],
          style="plain", num="04", tsize=14)
    s.arrow([(406, 547), (420, 547)], GRAY)
    s.text(592, 400, "分层 · 症状", 12, MUTED, 700)
    s.text(720, 400, "动态补丁 · 优先", 12, MUTED, 700)
    s.text(848, 400, "静态补丁 · 兜底", 12, MUTED, 700)
    layers = [("感知层", ["找不到规则和入口", "被噪音淹没"], "前置检查脚本", ["一次输出关键事实", "截断和过滤输出"],
               "入口与约定", ["技能描述", "全局约定"]),
              ("动作层", ["工具不会用", "多步连招繁琐"], "封装成脚本", ["多步变一条命令", "收紧参数"],
               "已验证写法", ["CLI 速查技能", "已验证参数组合"]),
              ("反馈层", ["走错了自己不知道", "报错看不懂"], "hook 拦截", ["执行前拦下", "报错附修复提示"],
               "经验记忆", ["feedback /", "reference 记忆"])]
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
    s.text(592, 703, "hook 只管 Claude Code；也影响 Codex 的做成脚本；做不成动态才落静态", 11, MUTED)
    s.arrow([(686, 294), (686, 354)], GRAY, label="展开", lpos=(686, 326))

    # 指标
    s.group(38, 744, 924, 200, "02 观测指标 · 跨期比比率")
    metrics = [("纠正类介入 / 百条", ["用户纠正 agent", "人工判读，正则预标"], 1),
               ("追问进度 / 百条", ["用户追问进度、卡顿", "过程看不见的信号"], 1),
               ("空确认 / 百条", ["agent 停下来问", "用户只回「好的」"], 1),
               ("自我更正 / 千次", ["agent 收回结论", "先核实再下结论"], 1),
               ("查 --help / 千次", ["速查技能的覆盖度", "高频的补进速查"], 1),
               ("工具报错 / 千次", ["按 error_kinds 细分", "参数 / 过期 / 超时"], 1),
               ("被拦 / 千次", ["权限拒绝、安全检查", "沙箱与 hook 拦截"], 1),
               ("高频流程 flows", ["实例数、平均步数", "专用工具采用率"], 0),
               ("hook 命中", ["命中与豁免，先自测", "3 期零命中提议删"], 0),
               ("委派与技能", ["一次通过、外移与漏派", "各技能按会话触发盘点"], 0),
               ("回放通过率", ["无提示新会话做对没", "模型裁判 + 人工复核"], 0),
               ("记忆体检", ["超长、过期、矛盾", "索引大小前后对比"], 0)]
    for i, (t, l, rate) in enumerate(metrics):
        x = 52 + (i % 6) * 151
        y = 764 + (i // 6) * 78
        s.box(x, y, 141, 70, t, l, style="step" if rate else "plain", tsize=13.5)
    s.text(52, 932, "百条 = 每百条用户消息，千次 = 每千次工具调用；会话量每期差很多，跨期只比比率；介入类以人工判读为准",
           11, MUTED)
    return s.render()


def agent_memory():
    s = SVG(1000, 748, "agent-memory：每晚提炼跨端共识并做存量复核，供三家 agent 检索与纠错回流")
    # 输入
    s.group(38, 45, 180, 270, "输入 · 会话与反馈", GRAY)
    for i, (t, a) in enumerate([("Claude 会话", "含 worktree，不含子代理"), ("Codex 会话", "排除派发和无头调用"),
                                ("agy 会话", "含 T3 Code 里的 agy"), ("便条与纠错", "note · report → inbox/")]):
        s.box(52, 64 + i * 61, 152, 54, t, [a], style="input", tsize=14)
    # 流水线
    s.group(232, 45, 530, 270, "每晚 03:30 · 增量四步 → 存量复核")
    X, W, H = [246, 374, 502, 630], 118, 90
    steps = [("01", "收集", ["按水位增量读", "排 bot/.no-memory", "凭证过滤"], "程序"),
             ("02", "提炼", ["排评测·过代码测", "引文与候选 ID", "stdin 传参"], "codex"),
             ("03", "整理", ["晚说为准·逐条回执", "漏答入队重试", "评测候选 skip"], "codex"),
             ("04", "发布", ["逐条校验·原子提交", "增量与复核分批", "双轨 revert"], "程序")]
    for x, (n, t, l, b) in zip(X, steps):
        s.box(x, 72, W, H, t, l, num=n, badge=b, tsize=14)
    s.arrow([(218, 117), (244, 117)], GRAY)
    for a, b in zip(X, X[1:]):
        s.arrow([(a + W, 117), (b - 2, 117)])
    s.box(246, 200, 118, 70, "触发", ["每晚 systemd", "--until · --no-review"], style="input", tsize=14)
    s.box(374, 200, 246, 70, "增量后 · 存量复核 review", ["0-token 门控：report / 仓变 / 7天轮转", "白名单取证 → 只读体检，写 review-state"],
          style="blue", badge="codex", tsize=13.5)
    s.box(630, 200, 118, 70, "运行记录", ["log/ 统计与复核", "反复失误交复盘"], style="record", tsize=14)
    s.arrow([(305, 198), (305, 164)], GRAY, dashed=True)
    s.arrow([(620, 235), (628, 235)], BLUE)
    s.arrow([(689, 162), (689, 198)], GRAY)
    # 记忆库
    s.group(786, 45, 176, 270, "记忆库 · 私有 git", GRAY)
    for i, (t, a) in enumerate([("MEMORY.md", "全局条目 + 项目入口"), ("global/", "跨项目的条目"),
                                ("projects/<仓库>/", "项目索引与条目"), (".state/", "水位、重试、复核态")]):
        s.box(798, 64 + i * 61, 152, 54, t, [a], style="record", tsize=14)
    s.arrow([(748, 117), (796, 117)])

    # 使用
    s.group(38, 350, 924, 114, "使用 · 三家共用一份全局约定")
    for i, (t, a, b) in enumerate([("Claude Code", "CLAUDE.md 全局约定", "agent-memory 技能"),
                                   ("Codex", "AGENTS.md 全局约定", "便条目录可写"),
                                   ("agy", "GEMINI.md 全局约定", "放行 note/find/report")]):
        s.box(52 + i * 162, 374, 150, 70, t, [a, b], style="dyn", tsize=14)
    s.box(538, 374, 200, 70, "find · note · report", ["find 多词/作用域/待核实", "note 记便条 · report 纠错"], tsize=14)
    s.box(750, 374, 198, 70, "优先级最低", ["全局约定 > 仓库现状 >", "agent 原生记忆 > 全局记忆"], style="plain", tsize=14)
    s.arrow([(874, 315), (874, 372)], label="按需读条目", lpos=(874, 333))
    s.arrow([(128, 372), (128, 317)], GRAY, dashed=True, label="会话 · note · report", lpos=(128, 336))

    # 条目
    s.group(38, 496, 924, 232, "条目 · 四类各有口径，正文格式统一")
    kinds = [("user · 用户是谁", ["角色、专长、背景", "跨项目的个人偏好", "项目内偏好归 project", "Why、How 可省"]),
             ("feedback · 怎么干活", ["说成一般要求的纠正", "长期授权、指定的默认做法", "不收单次纠正和拍板", "必须有 Why 和 How"]),
             ("project · 看不出的决定", ["选择理由、否决与重开条件", "跨仓约定、发布边界、归属", "不收进展和一次性安排",
                                       "必须有 Why"]),
             ("reference · 东西在哪", ["主机、看板、频道、入口命令", "≤15 行列表，不记凭证", "多步流程写进仓库文档",
                                     "Why、How 可省"])]
    for i, (t, l) in enumerate(kinds):
        s.box(52 + i * 228, 522, 216, 110, t, l, style="step" if i in (1, 2) else "plain", tsize=14)
    s.text(52, 660, "正文：结论 → Why: 理由 → How to apply: 何时、怎么用；frontmatter 五个字段 "
                    "name · description · type · sources · confirmed", 11.5, MUTED)
    s.text(52, 682, "范围看目录：默认记到会话所在仓库，用户明确泛化或与仓库无关才进 global/；不新建项目", 11.5, MUTED)
    s.text(52, 704, "不记：读代码能知道的、进展和一次性安排、助手的推测、凭证和第三方隐私、原始对话", 11.5, MUTED)
    return s.render()


def rstack_overview():
    s = SVG(1200, 804, "rstack：让 Agent 越用越准的三件套（agent-lead · agent-memory · agent-retro）")

    # 1. 顶部标题栏（适合独立发社交媒体的自解释抬头）
    s.add(f'<rect x="44" y="28" width="68" height="24" rx="12" fill="{CLAY_SOFT}"/>')
    s.text(78, 44, "rstack", 12.5, CLAY, 700, "middle")
    s.text(124, 46, "让 Agent 越用越准的三件套", 21, INK, 700)
    s.text(44, 73, "每次任务契约派发省上下文  ·  每晚定时提炼跨端共识  ·  每周复盘把失误沉淀成环境资产", 13, MUTED)

    s.add('<rect x="856" y="24" width="300" height="54" rx="10" fill="#FFFFFF" stroke="#E4DFD4" stroke-width="1.2"/>')
    s.text(1006, 44, "底层三端互通 · 任意主线程可当 Lead", 11, GRAY, 600, "middle")
    s.text(1006, 65, "Claude Code  ·  Codex  ·  Antigravity", 13, INK, 700, "middle")

    # 2. 顶部共享环境资产层（左右内边距严格对称 16px）
    s.group(44, 102, 1112, 92, "共享环境资产层 · 三端实时读取，记忆与复盘持续写回", SAGE)
    assets = [
        ("全局约定 AGENTS.md", ["统一委派判断与红线（三端软链同源）"], "plain"),
        ("三套技能与封装脚本", ["dispatch.sh · scan.py · rstack-memory"], "plain"),
        ("守卫与提醒 Hooks", ["高危命令拦截 · 连读 25 次委派提醒"], "plain"),
        ("私有目录 $RSTACK_HOME", ["模型路由配置 · 派发台账 · 私有记忆库"], "record"),
    ]
    for i, (t, lines, st) in enumerate(assets):
        s.box(60 + i * 274, 122, 258, 56, t, lines, style=st, tsize=13.5)

    # 顶部闭环连接箭头（54px 走廊，留足箭头与标签呼吸间距）
    s.arrow([(218, 194), (218, 246)], GRAY, dashed=True, label="读取路由与红线", lpos=(218, 220))
    s.arrow([(600, 248), (600, 196)], BLUE, label="发布跨端记忆", lpos=(600, 220))
    s.arrow([(982, 248), (982, 196)], SAGE, label="沉淀动态补丁", lpos=(982, 220))

    # 3. 中部三件套主卡片（三列网格：x = 44, 426, 808；w = 348）
    pillars = [
        dict(
            x=44, num="01", name="agent-lead", badge="每次任务 · 实时",
            color=CLAY, soft=CLAY_SOFT,
            slogan="主会话想清楚，执行者看清楚",
            cards=[
                ("七栏契约 · 后台派发", ["主会话定硬不变量与取舍；dispatch.sh", "采快照、拼信封红线，后台派独立会话执行"]),
                ("异构评审 · 独立审查", ["拍板前自动切异构模型族评方案，交付前", "只读独立审查；主管逐条裁决并亮出驳回"]),
                ("默认记账 · 按 Lead 归因", ["自动记当前 Lead 与执行模型，复核记一次", "通过、手修与契约缺口（scope / fact…）"]),
            ],
            foot="目标：外移约 80% 取证与执行验证的缓存读开销",
        ),
        dict(
            x=426, num="02", name="agent-memory", badge="每晚 03:30 · 定时",
            color=BLUE, soft=BLUE_SOFT,
            slogan="把确认过的决定变成三端共同记忆",
            cards=[
                ("三端增量收集 · 排除评测", ["按水位扫三端主会话、note 与 report；排除", "子代理、派发、Bot、评测与 .no-memory 目录"]),
                ("原话提炼 · 候选不漏 · 存量复核", ["带原话证据与候选级重试；增量后 0-token", "门控体检漂移，白名单取证写待核实状态"]),
                ("私有 Git 事务 · 三端闭环", ["全局约定 > 仓库现状 > 原生记忆 > 全局记忆；", "find 多词/别名检索，report 回流，双轨 revert"]),
            ],
            foot="目标：换 Agent 或新开会话不再丢历史拍板与坐标",
        ),
        dict(
            x=808, num="03", name="agent-retro", badge="每周一次 · 进化",
            color=SAGE, soft=SAGE_SOFT,
            slogan="怪环境不怪模型，把失误变成资产",
            cards=[
                ("全量扫描 · 委派与技能盘点", ["扫介入率、高成本流程、技能触发候选，", "汇总委派一次通过率、外移占比与长读漏派"]),
                ("拐点四问卡 · 动态补丁优先", ["回看偏离那一刻窗口（缺/脏信息、假信号），", "分诊感知 / 动作 / 反馈层，优先落脚本与 Hook"]),
                ("只读回放验收 · 自评估闭环", ["每条补丁配无提示回放题验证，下期回填；", "每两期评估复盘本身，零命中规则自动淘汰"]),
            ],
            foot="目标：同样的错不靠人提醒第二次，环境每周自愈",
        ),
    ]

    for p in pillars:
        px, col, soft = p["x"], p["color"], p["soft"]
        s.add(f'<rect x="{px}" y="248" width="348" height="354" rx="12" fill="#FFFFFF" stroke="{col}" stroke-width="1.8"/>')
        s.add(f'<rect x="{px + 16}" y="264" width="28" height="22" rx="11" fill="{soft}"/>')
        s.text(px + 30, 279, p["num"], 11.5, col, 700, "middle")
        s.text(px + 52, 281, p["name"], 18, INK, 700)
        bw = tw(p["badge"], 10.5) + 18
        bx = px + 348 - bw - 16
        s.add(f'<rect x="{bx}" y="264" width="{bw}" height="22" rx="11" fill="{soft}"/>')
        s.text(bx + bw / 2, 279, p["badge"], 10.5, col, 600, "middle")
        s.text(px + 16, 306, p["slogan"], 13, col, 700)

        for idx, (ct, clines) in enumerate(p["cards"]):
            cy = 322 + idx * 80
            s.box(px + 16, cy, 316, 70, ct, clines, style="plain", tsize=14)
        s.text(px + 16, 584, p["foot"], 11.5, MUTED, 500)

    # 4. 底部运行期原始事实流（54px 走廊）
    s.arrow([(218, 602), (218, 654)], CLAY, label="落盘台账与产物", lpos=(218, 628))
    s.arrow([(600, 656), (600, 604)], BLUE, label="按水位增量读", lpos=(600, 628))
    s.arrow([(982, 656), (982, 604)], SAGE, label="按周窗口扫描", lpos=(982, 628))

    s.add('<rect x="44" y="656" width="1112" height="44" rx="10" fill="#F0EDE5" stroke="#E4DFD4" stroke-width="1.2"/>')
    s.text(600, 683, "运行期事实底座：三端主会话记录  ·  派发台账 records.jsonl & 产物事件  ·  rstack-memory note 便条  ·  Hook 命中日志",
           12.5, INK, 600, "middle")

    # 5. 底部三条核心原则（与上方三列主卡片严格对齐：x = 44, 426, 808；w = 348）
    principles = [
        ("分工 · 省在缓存读", ["取证与执行验证外移，主会话只留给思考与裁决"]),
        ("落地 · 动态补丁优先", ["能用 Hook 拦截或脚本自动采集，不赌静态文档"]),
        ("边界 · 公开机制与私有数据分离", ["仓库只放通用框架并脱敏检查，数据只留本机"]),
    ]
    for i, (pt, plines) in enumerate(principles):
        s.box(44 + i * 382, 718, 348, 60, pt, plines, style="plain", tsize=13.5)

    return s.render(border=True)


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent
    out.mkdir(parents=True, exist_ok=True)
    (out / "overview.svg").write_text(rstack_overview(), encoding="utf-8")
    (out / "agent-lead.svg").write_text(agent_lead(), encoding="utf-8")
    (out / "agent-retro.svg").write_text(agent_retro(), encoding="utf-8")
    (out / "agent-memory.svg").write_text(agent_memory(), encoding="utf-8")
