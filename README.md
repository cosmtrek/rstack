# rstack

让 coding agent「越用越准」的三个技能，加上配套的 hook。从一套日常在用的个人技能里抽出来，只留框架和思路。

| 技能 | 一句话 | 解决什么问题 |
|---|---|---|
| [`claude-lead`](skills/claude-lead/SKILL.md) | Claude 当主管，codex 当执行者 | 主会话上下文最贵，却把大量时间花在翻文件、跑测试上 |
| [`agent-retro`](skills/agent-retro/SKILL.md) | 每周复盘会话记录，把 agent 的错误变成环境资产 | 同样的错这周纠正了，下周换个会话还会再犯 |
| [`agent-memory`](skills/agent-memory/SKILL.md) | 把各 agent 会话里已确认的事实和决定归入全局记忆 | 不同 agent 之间缺少共同的历史决定和偏好 |

三者是一个闭环：claude-lead 每次派发都记账；agent-memory 每晚把确认过的事实和决定沉淀下来；agent-retro 每周扫描所有会话、
在失败拐点归因，产出的补丁（hook、脚本、技能、约定、记忆）反过来改进包括另外两个在内的整个环境。

## claude-lead：Claude 当主管，codex 当执行者

<p align="center"><img src="docs/claude-lead.svg" alt="claude-lead 设计框架：Claude 主会话判断、写契约、复核、交付，codex 侦察、施工和审查，agy 在拍板前做方案评审，每轮记账、复盘、调整；契约分七栏" width="100%"></p>

- **委派省的是缓存读**：开销大头是上下文越大、轮数越多就越贵的缓存读，所以要移出去的是读文件和调试的轮次。
- **执行者看清楚，主管想清楚**：「侦察 → 拍板 → 施工 → 审查」，审查由另一个模型只读完成，主管逐条裁决。
- **返工几乎都是契约的锅**：契约按栏写，每栏语义固定；没核实过的规则写成待核假设。
- **按时机触发，hook 兜底**：描述写「什么任务、什么时刻该派」；连续只读太多时 hook 再提醒一次。

设计取舍见 [DESIGN.md](skills/claude-lead/DESIGN.md)。

## agent-retro：把 agent 的错误变成环境资产

<p align="center"><img src="docs/agent-retro.svg" alt="agent-retro 设计框架：八步每周复盘循环，失败点经拐点四问卡分诊到感知、动作、反馈三层，动态补丁优先，并用一组跨期比率指标观测" width="100%"></p>

- **怪环境，不怪模型**：结论要落到「那一刻缺了什么信号、多了什么噪音、哪个工具误导了它」。
- **介入即失败**：用户纠正或追问进度，都说明环境有缺陷；拍板、补需求不算。
- **只做有复利的修补，先看轨迹再动手**；能做成 hook、脚本的不写成文档。
- **补丁要能验收**：每条配一道只读回放题，全新会话、不给提示，看能否自己做对。
- **技能也要盘点**：对照本机技能清单按会话统计触发次数，分个人全局 / 项目 / 插件、点名 / 自动，给出停用、清除、改描述、合并的候选。
- **复盘本身也被复盘**：每两期看一次介入率、改动有效率、动静比、hook 误拦率和采纳率。

方法论和踩过的坑见 [DESIGN.md](skills/agent-retro/DESIGN.md)。

## agent-memory：跨 agent 全局记忆

<p align="center"><img src="docs/agent-memory.svg" alt="agent-memory 设计框架：每晚收集 Claude、Codex、agy 会话和便条，经收集、提炼、整理、发布四步写入私有 git 记忆库，三家 agent 通过同一份全局约定按需读取；条目分 user、feedback、project、reference 四类" width="100%"></p>

- **每晚增量提炼**：扫描 Claude Code、Codex 和 agy 会话，凭证过滤后只收已确认的事实、偏好和决定，写进私有记忆库 `$RSTACK_HOME/memory`。
- **优先级最低**：全局约定 > 仓库现状 > agent 自身记忆 > 全局记忆，冲突时以仓库为准。
- **按需读取**：先读顶层和当前仓库的 `MEMORY.md` 索引，再打开需要的条目；`rstack-memory find <词>` 检索，`rstack-memory note <内容>` 提交便条。
- **可回滚**：`run --dry-run` 预览，`status` 看状态，`revert` 撤回某批或某条，`rescan` 重读。

设计见 [DESIGN.md](skills/agent-memory/DESIGN.md)；安装器做了哪些授权、定时任务怎么配见 [docs/setup.md](docs/setup.md#agent-memory)。

## 支持的 harness

| 技能 / 组件 | Claude Code | Codex | Antigravity（agy） |
|---|---|---|---|
| `claude-lead` | ✅ 主会话 | ➖ 它本身就是执行者 | ➖ |
| `agent-retro` | ✅ | ✅ | ✅ |
| `agent-memory` / `rstack-memory` | ✅ | ✅ | ✅ |
| 会话扫描（复盘、记忆） | ✅ | ✅ | ✅ 排除子代理会话 |
| hooks（守卫、委派提醒） | ✅ | ➖ | ➖ |

各 harness 的细节（会话来源、目录、权限）见 [docs/setup.md](docs/setup.md#支持的-harness)。

## 安装

需要 [Claude Code](https://docs.claude.com/en/docs/claude-code)、已登录的 [Codex CLI](https://github.com/openai/codex)、Python 3.9+、Bash 和 Git；
派发还需要 GNU `timeout`（macOS：`brew install coreutils`），方案评审默认用已登录的 agy。

```bash
bash install.sh                          # 软链技能、初始化 $RSTACK_HOME、装提交前脱敏检查
bash install.sh --hooks                  # 可选：把 hook 合并进 Claude Code 设置（先备份）
bash install.sh --hooks --memory-timer   # 可选：再装记忆的每日定时单元（装后需手动启用）
```

然后把 [`global/AGENTS.example.md`](global/AGENTS.example.md) 里需要的规则合并进你的全局约定，新开会话。
安装行为、环境变量和私有配置见 [docs/setup.md](docs/setup.md)。

## 上手

1. 在 Claude Code 里调用 `/claude-lead`，挑一个只需读文件的任务走一次派发，复核后用 `ledger.py note` 记账。
2. 调用 `/agent-retro`。首期看最近七天：先确认扫描覆盖范围，再从 `turns.tsv` 挑出需要修补的失败点。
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
