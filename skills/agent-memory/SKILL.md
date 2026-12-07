---
name: agent-memory
description: 查询和提交跨 agent 的长期事实、偏好与决定。涉及历史决定、环境坐标或跨项目偏好时用 rstack-memory find；用 rstack-memory note 提交值得跨会话保留的内容。
---

# 跨 agent 全局记忆

- 用 `rstack-memory find <词>` 查标题、触发条件和路径，按需打开相关条目。
- 用 `rstack-memory note <内容>` 记明确确认的事实、决定和理由。也可从标准输入传入。当天提交到 inbox，定时任务归并。
- 采用全局约定、仓库现状、agent 自身记忆、全局记忆的优先顺序。Claude 保留项目自动记忆。
- 按「谁在什么条件下会改变哪一步」判断是否值得记。规则进全局约定，反复失误进复盘。授权、凭证、第三方隐私、会话原文、任务进度和代码细节不进入记忆。

维护者可用 `rstack-memory run --dry-run` 预览，`rstack-memory status` 查看状态，`rstack-memory revert <batch|条目路径>` 撤回。
私有数据目录为 `${RSTACK_HOME:-$HOME/.rstack}/memory`。条目及索引由发布器维护。
修改流水线或配置时，参阅 [DESIGN.md](DESIGN.md)。
