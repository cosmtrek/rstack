---
name: agent-memory
description: 查询和提交跨 agent 的长期事实、偏好与决定。涉及历史决定、环境坐标或跨项目偏好时用 rstack-memory find；用 rstack-memory note 提交值得跨会话保留的内容。
---

# 跨 agent 全局记忆

- 用 `rstack-memory find <词>` 查标题、触发条件和路径，按需打开相关条目。
- 浏览记忆时读顶层 `MEMORY.md` 和 `projects/<当前仓库名>/MEMORY.md`，再按需打开条目。顶层列出 `global/` 条目和项目入口，项目索引列出方向及本项目条目。所在目录决定范围，条目的 `type` 表示内容类型。
- 会话每晚会被扫描，对话里用户确认的内容不用另记。用户要求让所有 agent 记住，或你自己核实、对话里看不出来的事实，用 `rstack-memory note <内容>` 记（附理由，也可从标准输入传入），次日归并。Claude 照常写自动记忆，不为同一事实另记便条。
- 采用全局约定、仓库现状、agent 自身记忆、全局记忆的优先顺序。Claude 保留项目自动记忆。
- 按「谁在什么条件下会改变哪一步」判断是否值得记。规则进全局约定，反复失误进复盘。授权、凭证、第三方隐私、会话原文、任务进度和代码细节不进入记忆。

维护者可用 `rstack-memory run --dry-run` 预览，`rstack-memory status` 查看状态，`rstack-memory revert <batch|条目路径>` 撤回，`rstack-memory rescan <batch>` 让该批次里没发布条目的会话在下次带 `--since` 的运行中重读（修复发布器问题后补回丢失的条目），`rstack-memory run --since <起点> --until <日期>` 按天从旧到新回放历史。
私有数据目录为 `${RSTACK_HOME:-$HOME/.rstack}/memory`。条目及索引由发布器维护。
修改流水线或配置时，参阅 [DESIGN.md](DESIGN.md)。
