# rstack

[English](../../README.md) | 中文

面向多 Coding Agent（Antigravity、Codex、Claude Code）的本地编排、跨端记忆与每周复盘工具集。

## 为什么做 rstack

这套框架从日常高频多 Agent 协作中抽离而来，背后是两个核心出发点：

- **多模型分工与互相监督。** 各家模型的能力侧重点和盲区不同。把规划拍板、沙箱执行和独立评审/审查拆给不同模型族，并按模型持续记账，既能发挥各自优势、避免同族自评，也能在某个模型出现降智或退化时第一时间从数据里看出来。
- **别把所有状态塞进上下文。** 写 Skill 应该像做软件工程，而不是把复杂流程硬塞进脆弱的长 Prompt。把水位线、重试队列、台账、门控和事务提交放进确定性脚本与本地持久化状态机（Git + JSONL），让模型专注做它擅长的判断。

## 解决了什么问题

- **上下文膨胀、自评盲区与降智难察觉**：在主会话里翻文件、跑调试会把缓存读开销拉爆（抽样约占 80%）；同一模型族自审容易漏掉共同盲区；缺少按模型维度的台账时，模型质量波动全靠体感猜测。
- **跨 Agent 失忆**：在一个工具里确认过的决定、偏好和环境坐标，换个 Agent 或新开会话就全部丢失。
- **同类错误每周反复纠正**：聊天里的纠正下周就会重演，一味往静态提示词里加规则只会增加噪音，且无法证明修补真的有效。

## 方案是什么

`rstack` 用三个有状态技能加配套 Hook 组成闭环——基于 Bash、Python 标准库与 Git。工作流状态和记忆均存储在本地，无需向量数据库或独立托管服务。

委派执行、记忆处理和回放会通过本地配置的模型 CLI 把相关任务上下文或会话内容发给模型提供商，并消耗相应的 token。记忆的 `--dry-run` 预览也可能调用模型。

<p align="center"><img src="overview.svg" alt="rstack Agent 三件套闭环概览：agent-lead 每次任务契约派发与记账，agent-memory 每晚提炼跨端记忆，agent-retro 每周复盘沉淀动态补丁写回共享环境层" width="100%"></p>

| 技能 | 在闭环里的角色 | 抽离到上下文之外的状态 |
|---|---|---|
| [`agent-lead`](../../skills/agent-lead/SKILL.md) | 主会话按契约派发、方案评审、代码审查与跨模型族独立评估 | 原子 run 目录、工作区快照、按 Lead 与执行模型记录的 `records.jsonl` 台账 |
| [`agent-memory`](../../skills/agent-memory/SKILL.md) | 每晚增量提炼已确认事实与决定 + 门控存量漂移复核 | 私有 Git 记忆库、`.state/` 水位线、待处理会话、撤回墓碑与复核状态 |
| [`agent-retro`](../../skills/agent-retro/SKILL.md) | 每周扫描三端会话与委派台账，把人工介入沉淀成动态补丁 | `metrics.jsonl`、`turns.tsv`、改动台账、定向只读模型回放 |

技能指令（`SKILL.md`）、契约模板与台账模板统一维护英文单源。

三者构成持续演进的闭环：`agent-lead` 记录每次派发与审查结果；`agent-memory` 每晚沉淀确认过的事实并检测漂移；`agent-retro` 每周汇总三端会话和委派台账，把高频失败点沉淀为 Hook、脚本、技能、规则或记忆，并用确定性测试或定向模型回放验收。

### agent-lead：主会话当 Lead，契约派发与多模型制衡

<p align="center"><img src="agent-lead.svg" alt="agent-lead 设计框架：侦察、施工、需求核验、整单盲审、异构方案评审和台账记录" width="100%"></p>

- **任一主会话都能当 Lead**：Antigravity（agy）、Codex 或 Claude Code 都可运行这套流程，私有配置 `agent-lead.json` 提供模型参考与各环节路由。
- **委派省的是缓存读**：开销大头是上下文越大、轮数越多就越贵的缓存读，所以要移出去的是读文件和调试的轮次。
- **执行者看清楚，主管想清楚**：「侦察 → 拍板（复杂方案先异构评审）→ 施工 → 需求核验」。风险较高的改动核验通过后，用 `REVIEW_BASE=<ref>` 派发脱离 brief 的整单盲审。需要不受已有结论影响的第二视角时，用原始材料派发独立评估（`STAGE=评估`），由主管裁决发现。路由见[安装与配置](setup.md#支持的-harness)。
- **返工几乎都是契约的锅**：契约按七栏写，每栏语义固定；没核实过的规则写成待核假设；每轮默认记账，支持按 Lead 和执行模型对比。

设计取舍见 [DESIGN.md](skills/agent-lead/DESIGN.md)。

### agent-memory：跨 agent 全局记忆

<p align="center"><img src="agent-memory.svg" alt="agent-memory 设计框架：每晚收集 agy、Codex、Claude Code 会话、便条与纠错报告，经收集、提炼、整理、发布写入私有 git 记忆库，并在增量后按门控执行只读存量复核（防漂移）；三家 agent 共用全局约定按需检索与纠错回流；条目分 user、feedback、project、reference 四类" width="100%"></p>

- **每晚增量提炼**：扫描 Antigravity（agy）、Codex 和 Claude Code 主会话，排除评测/模拟对话及 `.no-memory` 目录，凭证过滤后只收已确认的事实、偏好和决定，写进私有记忆库 `$RSTACK_HOME/memory`，发布经校验的归并操作。
- **每日增量后存量复核（只读体检）**：增量提交后按 0-token 门控检查有效纠错报告、条目原文中命中的变更路径（含重命名和删除）和新过期的绝对日期，按白名单取证并输出独立维护批次（更新 `.state/review-state.json` 与复核报告，不改写条目正文和 `confirmed`）。手动复核另支持旧条目轮转。
- **优先级最低**：全局约定 > 仓库现状 > agent 自身记忆 > 全局记忆，冲突时以仓库为准。
- **按需检索与纠错回流**：`rstack-memory find <词>` 支持多词计分、`--here`/`--topic`/`--global` 与历史别名并展示确认日期和 `[待核实]` 标记；检索读取固定 Git 提交。`rstack-memory note` 提交便条，`rstack-memory report` 无需发布锁即可递交纠错证据。
- **可回滚**：`run --dry-run` / `review --dry-run` 预览，`status` 只读查看对账状态，`revert` 区分撤回事实（写撤回记录）与回滚维护批次（不污染原来源），`rescan` 重读。

设计见 [DESIGN.md](skills/agent-memory/DESIGN.md)；安装器做了哪些授权、定时任务怎么配见 [docs/setup.md](setup.md#agent-memory)。

### agent-retro：把 agent 的错误变成环境资产

<p align="center"><img src="agent-retro.svg" alt="agent-retro 设计框架：四步复盘流程，核验上期改动，分诊会话和委派台账，追踪拐点，按层验收已批准改动" width="100%"></p>

- **怪环境，不怪模型**：结论要落到「那一刻缺了什么信号、多了什么噪音、哪个工具误导了它」。
- **通读短用户消息**：人工区分纠正、追问进度与拍板、补需求。正则仅提示分诊，v14 已将介入和自我纠正比率移出正式指标。
- **委派效果与效率一起看**：自动汇总本期 `agent-lead` 的一次通过率、各 Lead 模型的契约缺口、三端 token 外移占比以及长读未派的漏派主会话。
- **只做有复利的修补，先看轨迹再动手**；能做成 hook、脚本的不写成文档；脚本、hook 和台账用确定性测试验收，高风险提示词或行为规则用定向只读回放验收。
- **技能也要盘点**：对照本机技能清单按会话统计触发次数，分个人全局 / 项目 / 插件、点名 / 自动，关注 28 天未用的技能和插件、低使用量的长描述、点名比例过高的技能。
- **下期跟踪效果**：按台账记录的证据回看改动。复盘流程出现具体问题时，参考[按需检查清单](../../skills/agent-retro/references/tune.md)。

方法论和踩过的坑见 [DESIGN.md](skills/agent-retro/DESIGN.md)。

## 支持的 harness

| 技能 / 组件 | Antigravity（agy） | Codex | Claude Code |
|---|---|---|---|
| `agent-lead` | ✅ 主会话及只读侦察、方案评审、代码审查、独立评估 | ✅ 主会话及全部执行阶段 | ✅ 主会话及维护模式的无状态只读后端 |
| `agent-retro` | ✅ | ✅ | ✅ |
| `agent-memory` / `rstack-memory` | ✅ | ✅ | ✅ |
| 会话扫描与 token 统计 | ✅ 有层级元数据时排除子代理，并过滤无头派发 | ✅ 区分交互主会话与无头派发 | ✅ |
| hooks（守卫、委派提醒） | ✅ `run_command` 守卫、`PostToolUse` 计数 + `PreInvocation` 注入提醒 | `hooks.json` 实时运行命令守卫，只读统计口径供复盘共用 | ✅ |

各 harness 的细节（会话来源、目录、权限）见 [docs/setup.md](setup.md#支持的-harness)。

## 语言支持

介绍和设计文档提供中英双语版本，技能指令以英文单源维护。部分脚本 CLI 参数、台账枚举、内部标记和诊断输出仍使用中文。请原样保留文档标明的协议字面量。

通读 `turns.tsv` 中的所有短用户消息。内置正则主要匹配中文，仅提供可选的人工分诊提示。可参照[示例配置](../../skills/agent-retro/config.example.json)补充所用语言的匹配模式。

## 安装

从你常用的主会话开始，Antigravity（`agy`）、[Codex](https://github.com/openai/codex) 或 [Claude Code](https://docs.claude.com/en/docs/claude-code) 均可。默认执行后端需要登录 Codex CLI。另需安装 Python 3.11+、Bash、Git 和 GNU `timeout`（macOS：`brew install coreutils`）。

默认安装会链接技能和 `~/.local/bin/rstack-memory`，初始化 `$RSTACK_HOME`，并为本仓库安装提交前脱敏检查。安装器会在 Codex 的 `config.toml` 中把记忆 inbox 加入 `writable_roots`。检测到 Antigravity CLI 配置目录时，会在 `settings.json` 中放行 `rstack-memory note`、`find`、`report` 和记忆目录读取。修改前会备份已有配置。将 `CODEX_SKILL_DIR` 或 `AGY_SKILL_DIR` 设为空字符串，可以跳过相应宿主的技能链接和记忆授权。`--hooks` 另外更新 Antigravity 与 Claude Code 的 hook 设置，并把命令守卫合并进 Codex 已有的 `hooks.json`。

```bash
bash install.sh
bash install.sh --hooks                  # 可选：把 hook 合并进 agy、Codex 与 Claude Code 设置（先备份）
bash install.sh --hooks --memory-timer   # 可选：再装记忆的每日定时单元（装后需手动启用）
```

然后把 [`global/AGENTS.example.md`](global/AGENTS.example.md) 里需要的规则合并进你的全局约定，按需复制 `skills/agent-lead/config.example.json` 到 `$RSTACK_HOME/config/agent-lead.json`，新开会话。
安装行为、环境变量和私有配置见 [docs/setup.md](setup.md)。

## 上手

1. 在任一主会话（Antigravity（agy）、Codex 或 Claude Code）里调用 `/agent-lead`，挑一个只需读文件的任务走一次派发，复核后用 `ledger.py note` 记账。
2. 调用 `/agent-retro`。首期看最近七天：先确认扫描覆盖范围和 `lead` 委派指标，再从 `turns.tsv` 和漏派样本挑出需要修补的失败点。
3. 用合成题试跑回放，确认 Codex 能被调起：

   ```bash
   python3 -I skills/agent-retro/scripts/replay.py --example --out "$(mktemp -d)"
   ```

4. 之后每周复盘一次，按层验收已批准的补丁。高风险行为题保存在 `$AGENT_RETRO_DIR/replays/`，用 `--only` 定向重跑。

## 文档

- [docs/setup.md](setup.md)：安装细节、环境变量、各 harness 的接入、公开与私有、从旧版升级
- [docs/layout.md](layout.md)：仓库目录说明
- 各技能的 `SKILL.md`（怎么做）和 `DESIGN.md`（为什么这么做）
- [AGENTS.md](../../AGENTS.md)：双语维护约定与验收命令（英文）

技能里的规则是从一个具体环境里长出来的。搬到你的环境后，**按你自己的台账改**，别当成定律；环境相关的改动写进 `$RSTACK_HOME`。

## 许可证

[MIT](../../LICENSE)
