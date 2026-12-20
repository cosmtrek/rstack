# rstack

<p align="center"><img src="docs/overview.svg" alt="rstack Agent 三件套闭环概览：agent-lead 每次任务契约派发与记账，agent-memory 每晚提炼跨端记忆，agent-retro 每周复盘沉淀动态补丁写回共享环境层" width="100%"></p>

让 Agent「越用越准」的三个技能，加上配套的 hook。从一套日常在用的个人技能里抽出来，只留框架和思路。

| 技能 | 一句话 | 解决什么问题 |
|---|---|---|
| [`agent-lead`](skills/agent-lead/SKILL.md) | 主会话当 Lead，契约派发与多模型制衡 | 主会话上下文最贵，却把大量时间花在翻文件、跑测试上 |
| [`agent-retro`](skills/agent-retro/SKILL.md) | 每周复盘会话与委派台账，把 agent 的错误变成环境资产 | 同样的错这周纠正了，下周换个会话还会再犯 |
| [`agent-memory`](skills/agent-memory/SKILL.md) | 把各 agent 会话里已确认的事实和决定归入全局记忆 | 不同 agent 之间缺少共同的历史决定和偏好 |

三者是一个闭环：`agent-lead` 每次派发都记账（含当前 Lead 与执行侧模型）；`agent-memory` 每晚把确认过的事实和决定沉淀下来；`agent-retro` 每周扫描三端会话与委派台账、在失败拐点和漏派会话归因，产出的补丁（hook、脚本、技能、约定、记忆）反过来改进包括另外两个在内的整个环境。

## agent-lead：主会话当 Lead，契约派发与多模型制衡

<p align="center"><img src="docs/agent-lead.svg" alt="agent-lead 设计框架：主会话（Claude / agy / Codex）判断、写契约、复核、交付，dispatch.sh 后台派发侦察、施工和审查（默认 codex），异构模型族在拍板前做方案评审，每轮自动记 Lead 并记账、复盘、调整；契约分七栏" width="100%"></p>

- **不绑定单一默认 Lead**：当前主线程（Claude Code、Antigravity/agy 或 Codex）即作为 Lead 模仿这套流程，私有配置 `agent-lead.json` 提供模型参考与各环节路由。
- **委派省的是缓存读**：开销大头是上下文越大、轮数越多就越贵的缓存读，所以要移出去的是读文件和调试的轮次。
- **执行者看清楚，主管想清楚**：「侦察 → 拍板（复杂方案先异构评审）→ 施工 → 审查」，评审和审查自动避开同模型族自评，主管逐条裁决。
- **返工几乎都是契约的锅**：契约按七栏写，每栏语义固定；没核实过的规则写成待核假设；每轮默认记账，支持按 Lead 和执行模型对比。

设计取舍见 [DESIGN.md](skills/agent-lead/DESIGN.md)。

## agent-retro：把 agent 的错误变成环境资产

<p align="center"><img src="docs/agent-retro.svg" alt="agent-retro 设计框架：八步每周复盘循环，输入三端会话与委派台账，失败点经拐点四问卡分诊到感知、动作、反馈三层，动态补丁优先，并用一组跨期比率与委派外移指标观测" width="100%"></p>

- **怪环境，不怪模型**：结论要落到「那一刻缺了什么信号、多了什么噪音、哪个工具误导了它」。
- **介入即失败**：用户纠正或追问进度，都说明环境有缺陷；拍板、补需求不算。
- **委派效果与效率一起看**：自动汇总本期 `agent-lead` 的一次通过率、各 Lead 模型的契约缺口、三端 token 外移占比以及长读未派的漏派主会话。
- **只做有复利的修补，先看轨迹再动手**；能做成 hook、脚本的不写成文档；每条补丁配只读回放题验收。
- **技能也要盘点**：对照本机技能清单按会话统计触发次数，分个人全局 / 项目 / 插件、点名 / 自动，给出停用、清除、改描述、合并的候选。
- **复盘本身也被复盘**：每两期看一次介入率、改动有效率、动静比、委派外移率、hook 误拦率和采纳率。

方法论和踩过的坑见 [DESIGN.md](skills/agent-retro/DESIGN.md)。

## agent-memory：跨 agent 全局记忆

<p align="center"><img src="docs/agent-memory.svg" alt="agent-memory 设计框架：每晚收集 Claude、Codex、agy 会话、便条与纠错报告，经收集、提炼、整理、发布写入私有 git 记忆库，并在增量后按门控执行只读存量复核（防漂移）；三家 agent 共用全局约定按需检索与纠错回流；条目分 user、feedback、project、reference 四类" width="100%"></p>

- **每晚增量提炼**：扫描 Claude Code、Codex 和 agy 主会话，排除评测/模拟对话及 `.no-memory` 目录，凭证过滤后只收已确认的事实、偏好和决定，写进私有记忆库 `$RSTACK_HOME/memory`；未确认处置的候选进入受管队列重试，避免静默丢失。
- **每日增量后存量复核（只读体检）**：增量提交后按 0-token 门控检查纠错报告、仓库变更（含重命名/删除）、新过期日期及 7 天冷却轮转，按白名单取证并输出独立维护批次（更新 `.state/review-state.json` 与复核报告，不改写条目正文和 `confirmed`）。
- **优先级最低**：全局约定 > 仓库现状 > agent 自身记忆 > 全局记忆，冲突时以仓库为准。
- **按需检索与纠错回流**：`rstack-memory find <词>` 支持多词计分、`--here`/`--topic`/`--global` 与历史别名并展示确认日期和 `[待核实]` 标记；`rstack-memory note` 提交便条；执行时发现过时条目用 `rstack-memory report` 递交证据回流。
- **可回滚**：`run --dry-run` / `review --dry-run` 预览，`status` 看状态，`revert` 区分撤回事实（写撤回记录）与回滚维护批次（不污染原来源），`rescan` 重读。

设计见 [DESIGN.md](skills/agent-memory/DESIGN.md)；安装器做了哪些授权、定时任务怎么配见 [docs/setup.md](docs/setup.md#agent-memory)。

## 支持的 harness

| 技能 / 组件 | Claude Code | Codex | Antigravity（agy） |
|---|---|---|---|
| `agent-lead` | ✅ 主会话 & 只读后端 | ✅ 主会话 & 默认执行/审查后端 | ✅ 主会话 & 只读评审/审查/侦察后端 |
| `agent-retro` | ✅ | ✅ | ✅ |
| `agent-memory` / `rstack-memory` | ✅ | ✅ | ✅ |
| 会话扫描与 token 统计 | ✅ | ✅ 区分交互主会话与无头派发 | ✅ 排除子代理与无头派发 |
| hooks（守卫、委派提醒） | ✅ | ➖ 读数口径供复盘共用 | ✅ `run_command` 守卫、`PostToolUse` 计数 + `PreInvocation` 注入提醒 |

各 harness 的细节（会话来源、目录、权限）见 [docs/setup.md](docs/setup.md#支持的-harness)。

## 安装

需要已登录的 [Codex CLI](https://github.com/openai/codex)（默认执行后端），以及你作为主会话或异构评审使用的 [Claude Code](https://docs.claude.com/en/docs/claude-code) / Antigravity（`agy`）、Python 3.11+、Bash、Git 和 GNU `timeout`（macOS：`brew install coreutils`）。

```bash
bash install.sh                          # 软链三个技能到三端、初始化 $RSTACK_HOME、装提交前脱敏检查
bash install.sh --hooks                  # 可选：把 hook 合并进 Claude Code 与 Antigravity 设置（先备份）
bash install.sh --hooks --memory-timer   # 可选：再装记忆的每日定时单元（装后需手动启用）
```

然后把 [`global/AGENTS.example.md`](global/AGENTS.example.md) 里需要的规则合并进你的全局约定，按需复制 `skills/agent-lead/config.example.json` 到 `$RSTACK_HOME/config/agent-lead.json`，新开会话。
安装行为、环境变量和私有配置见 [docs/setup.md](docs/setup.md)。

## 上手

1. 在任一主会话（Claude Code、agy 或 Codex）里调用 `/agent-lead`，挑一个只需读文件的任务走一次派发，复核后用 `ledger.py note` 记账。
2. 调用 `/agent-retro`。首期看最近七天：先确认扫描覆盖范围和 `lead` 委派指标，再从 `turns.tsv` 和漏派样本挑出需要修补的失败点。
3. 用合成题试跑回放，确认 Codex 能被调起：

   ```bash
   python3 -I skills/agent-retro/scripts/replay.py --example --out "$(mktemp -d)"
   ```

4. 之后每周复盘一次，每条采纳的补丁在 `$AGENT_RETRO_DIR/replays/` 写一道回放题。

## 文档

- [docs/setup.md](docs/setup.md)：安装细节、环境变量、各 harness 的接入、公开与私有、从旧版升级
- [docs/layout.md](docs/layout.md)：仓库目录说明
- 各技能的 `SKILL.md`（怎么做）和 `DESIGN.md`（为什么这么做）

技能里的规则是从一个具体环境里长出来的。搬到你的环境后，**按你自己的台账改**，别当成定律；环境相关的改动写进 `$RSTACK_HOME`。
