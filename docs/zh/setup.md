# 安装与配置

[English](../../docs/setup.md) | 中文

## install.sh 做了什么

- **软链技能**：`agent-lead`、`agent-retro`、`agent-memory` 同时装到 agy 的 `~/.gemini/config/skills`、Codex 的 `~/.codex/skills` 和 Claude Code 的 `~/.claude/skills`。
  已有同名技能时跳过，不覆盖。遵循 `GEMINI_HOME`、`CODEX_HOME`、`CLAUDE_CONFIG_DIR`；`AGY_SKILL_DIR` / `CODEX_SKILL_DIR` / `CLAUDE_SKILL_DIR` 可指定其他目录，设为空字符串就跳过相应宿主的技能链接。将 `AGY_SKILL_DIR` 或 `CODEX_SKILL_DIR` 设为空也会跳过对应的记忆授权。
- **清理旧软链**：已从仓库移除或改名的技能（如 `bot-retro`、`claude-lead`），只要软链指向本仓库就自动删掉。
- **初始化私有目录** `$RSTACK_HOME`（默认 `~/.rstack`，权限 700），见下文「公开与私有」。
- **装提交前脱敏检查**：给本仓库装 git pre-commit hook；已有别的 pre-commit 时只提示不覆盖。
- 记忆相关的授权见下文 [agent-memory](#agent-memory)。

扫描和派发使用内置默认配置。要定制模型组合或补充规则，把各 `*.example.*` 复制进 `$RSTACK_HOME/config/` 再改。

## 语言支持

介绍和设计文档提供中英双语版本，技能指令以英文单源维护。部分脚本 CLI 参数、台账枚举、内部标记和诊断输出仍使用中文。请原样保留文档标明的协议字面量。

通读 `turns.tsv` 中的所有短用户消息。内置正则主要匹配中文，仅提供可选的人工分诊提示。可参照[示例配置](../../skills/agent-retro/config.example.json)补充所用语言的匹配模式。

## 环境变量

| 变量 | 作用 | 默认 |
|---|---|---|
| `AGENT_LEAD_CONFIG` | Lead 默认身份和各阶段 Codex 模型与推理强度 | `$RSTACK_HOME/config/agent-lead.json` |
| `MODEL` / `EFFORT` / `SERVICE_TIER` | 覆盖单次派发的 Codex 模型、推理强度和服务档 | 读取配置或内置默认值 |
| `LEAD_CLI` / `LEAD_MODEL` | 覆盖本次记账与异构评审识别的当前主会话宿主与模型 | 从会话环境自动识别，回退 `agent-lead.json` |
| `TIMEOUT` | 单次派发超时（秒） | 配置 `timeout` 或 1800 |
| `DELEGATE_WRITABLE` | 派发时长期放行的可写目录（可改配在 `agent-lead.json` 的 `writable_dirs`） | 无 |
| `ADD_DIRS` | 单次派发或续派额外放行的目录，以空格分隔 | 无 |
| `RSTACK_HOME` | 私有根目录：配置、复盘产物、运行日志 | `~/.rstack` |
| `AGENT_RETRO_DIR` | 复盘记录目录 | `$RSTACK_HOME/agent-retro` |
| `AGENT_RETRO_CONFIG` | `scan.py` 配置文件 | `$RSTACK_HOME/config/agent-retro.json` |
| `AGY_BRAIN_DIRS` | 额外扫描的 agy brain 目录，冒号分隔，支持通配符 | 无（默认已扫 `${GEMINI_HOME:-~/.gemini}/*/brain`） |
| `AGY_SKILL_DIR` | `install.sh` 安装 agy 技能的目录，空字符串跳过 | `${GEMINI_HOME:-~/.gemini}/config/skills` |
| `REPLAY_MODEL` | 回放和裁判用的模型 | codex 默认 |
| `MEMORY_MODEL` | 记忆提炼用的模型 | 见 `agent-memory` 配置 |

## 支持的 harness

| 技能 / 组件 | Antigravity（agy） | Codex | Claude Code |
|---|---|---|---|
| `agent-lead` 主会话（Lead） | ✅ | ✅ | ✅ |
| `agent-lead` 执行后端（`dispatch.sh`） | | 全阶段，含沙箱施工与 `RESUME` 续派 | |
| [`agent-retro`](../../skills/agent-retro/SKILL.md) 技能 | ✅ 安装到 `~/.gemini/config/skills` | ✅ | ✅ |
| [`agent-memory`](../../skills/agent-memory/SKILL.md) 技能与 `rstack-memory` | `settings.json` 放行 `note`、`find` 和记忆目录读取 | 便条目录加入 `writable_roots` | ✅ |
| 全局约定（手动链到同一份源文件） | ✅ `~/.gemini/GEMINI.md` | ✅ `~/.codex/AGENTS.md` | ✅ `~/.claude/CLAUDE.md` |
| 记忆夜间扫描 | ✅ 排除子代理、深度未知的会话暂缓 | ✅ | ✅ |
| `scan.py` 与 `turn.py` 读会话 | `ag:` | `cx:` | `cl:` |
| `replay.py` 回放 | ✅ | ✅ | ✅ |

所有派发阶段和模型回放均由 Codex 执行。侦察和施工默认用最新 `sol` 的中等推理强度。代码审查（`REVIEW_BASE=<ref>`）、方案评审（`STAGE=评审`）和独立评估（`STAGE=评估`）默认用最新 `astra` 的高推理强度。可按[示例配置](../../skills/agent-lead/config.example.json)调整各阶段的模型和推理强度。独立审查请选择与 Lead 不同的模型族。

代码审查与方案评审使用只读沙箱并关闭审批。侦察与独立评估使用 `workspace-write` 写入 run 产物，并遵守契约对仓库的只读边界。施工与续派也使用 `workspace-write`。

agy 的会话从 `<brain>/<conversationId>/.system_generated/logs/transcript_full.jsonl`（没有就读 `transcript.jsonl`）读，
工作区和子代理层级从 brain 上一层的 `conversation_summaries.db` 只读取（缺失时照常扫描，只是覆盖统计里没有工作区、不排除子代理）。
默认扫描 `${GEMINI_HOME:-~/.gemini}/*/brain`。可通过 `AGY_BRAIN_DIRS` 或私有 `agent-retro.json` 的 `agy_brain_dirs` 增加路径。复盘扫描也包含 T3 Code 的 Antigravity 会话。

## agent-memory

- 安装器把 `rstack-memory` 链入 `~/.local/bin`，建好 `$RSTACK_HOME/memory/inbox/`。
- 安装器备份 `config.toml` 后将 inbox 加入 Codex 全局 `writable_roots`。若 Antigravity CLI 配置目录存在，会备份 `settings.json`，再放行 `rstack-memory note`、`find` 和记忆目录读取。交互式 agent 通过 inbox 提交便条，定时任务或维护者用 `run` 发布正式记忆。全局约定见 [global/AGENTS.example.md](global/AGENTS.example.md)。
- `--memory-timer` 安装每日 03:30 的 systemd 用户定时单元，首次安装时把包含 Node 的 PATH 写入 `${XDG_CONFIG_HOME:-~/.config}/rstack/memory.env`，以便服务找到 fnm 或 nvm 安装的 Codex。在 Linux 上安装后，启用并检查定时器。

  ```bash
  systemctl --user daemon-reload
  systemctl --user enable --now rstack-memory.timer
  systemctl --user list-timers rstack-memory.timer
  journalctl --user -u rstack-memory.service
  ```

  macOS 或其他无 systemd 的环境可自行用 launchd 或 cron 调度 `rstack-memory run`。自定义 `XDG_CONFIG_HOME` 或 `RSTACK_HOME` 时，须让服务单元的 `EnvironmentFile` 与 `RSTACK_HOME` 对应实际安装路径。随附服务默认读取 `%h/.config/rstack/memory.env`。
- 将 `skills/agent-memory/config.example.json` 复制到 `$RSTACK_HOME/config/agent-memory.json` 来定制模型、每日 token 预算、会话来源、排除目录和别名。`.no-memory` 可排除目录及其子目录。
- 下列命令均以 `rstack-memory` 开头。
  - `find [--here | --topic <项目>] [--global] <词…>` 检索条目。
  - `note <内容>` 提交便条。
  - `run [--since <ISO 日期或时间>] [--dry-run]` 执行或预览夜间增量流程。
  - `status` 查看对账状态，`revert <批次|条目>` 回滚批次或撤回条目。

## 公开与私有

本仓库是公开的，只放**通用机制和修复**；和你的环境绑定的东西一律放私有目录 `$RSTACK_HOME`：

```
$RSTACK_HOME/
  config/
    agent-lead.json     Lead 身份、各阶段 Codex 模型和推理强度、writable_dirs
    agent-retro.json    流程领域、包装脚本匹配、分诊提示、会话来源和技能目录
    agent-memory.json   记忆模型、每日预算、会话来源、别名
    envelope.local.md   本机红线，接在通用信封及适用的代码信封之后
    denylist.txt        check_public.sh 额外拦截的敏感词（项目名、内部域名……），一行一个
  agent-retro/          复盘产物：<年>-W<周>/、metrics.jsonl、ledger/、replays/
  memory/               全局记忆库（git）和 inbox/
  state/
    delegate/           agent-lead 台账 records.jsonl 和每次派发的产物 runs/
```

- **判断放哪**：只对你的环境成立的规则、默认模型偏好、正则、事例写进 `$RSTACK_HOME`；换一个人的环境也成立的机制改进和 bug 修复才改仓库。
- **提交前必须跑脱敏检查**：`bash scripts/check_public.sh`（检查暂存区；`--all` 查全部，也可以传文件名）。拦本机绝对路径、IP、邮箱、UUID、
  长十六进制串、常见密钥前缀、当前用户名和主机名、`denylist.txt` 里的词，以及私有文件名；确属误报的行加 `check-public:ignore`。
- **防误写入**：`scan.py`、`replay.py` 的输出目录落在仓库里会直接报错；`.gitignore` 也忽略了复盘产物和 `*.local.*`。
- **保管本地记录**。扫描会读取本机 Antigravity、Codex 和 Claude Code 会话，报告可能包含原始消息、命令、路径和环境标识。用于复盘和回放的模型会收到相关样本、题面和回答。
- **夜间记忆和预览会调用模型**。当工作进入模型阶段时，`run` 和 `run --dry-run` 会通过 Codex 发送选中的会话摘录、便条或已有记忆，并消耗模型 token。模式过滤可能遗漏凭证。用 `.no-memory` 或配置排除项可将指定会话排除在记忆流程之外。
- 仓库里的 `ledger/` 和 `replays/examples/` 只是模板，自己的记录放 `$RSTACK_HOME/agent-retro`。

## 从旧版升级

- `claude-lead` 改名为 `agent-lead`：重跑 `bash install.sh` 会自动清掉指向本仓库的 `claude-lead` 旧软链，并把 `agent-lead` 链入 Antigravity（agy）、Codex 和 Claude Code；运行状态目录 `$RSTACK_HOME/state/delegate/` 保持不变，历史 `records.jsonl` 无需搬迁（旧记录的 Lead 自动归为 `claude（旧）`），技能盘点自动把旧名归并到 `agent-lead`。按需复制 `skills/agent-lead/config.example.json` 到 `$RSTACK_HOME/config/agent-lead.json`。
- 旧路径（`~/notes/retro`、`~/.local/state/agent-delegate`、`~/.local/share/agent-delegate/runs`、
  `$AGENT_RETRO_DIR/config.json`）不再读取，需要历史数据就自己挪进对应目录（`config.json` 改名 `agent-retro.json`，`runs/` 挪到 `state/delegate/runs/`）。
- `weekly-retro` 改名为 `agent-retro`：删掉旧技能软链后重跑 `install.sh`；`$RSTACK_HOME/retro/` 挪到 `$RSTACK_HOME/agent-retro/`，
  `config/retro.json` 改名 `config/agent-retro.json`，`RETRO_DIR` / `RETRO_CONFIG` 改成 `AGENT_RETRO_DIR` / `AGENT_RETRO_CONFIG`。旧名的复盘会话仍会被识别并排除。
- `bot-retro` 已移除：重跑 `install.sh` 会清掉指向本仓库的旧软链；`$RSTACK_HOME/bot-retro/` 和 `config/bot-retro.json` 不再使用，可自行删除或保留备查。
- `hooks/` 已移除：如果此前运行过 `bash install.sh --hooks`，请从 `${GEMINI_HOME:-~/.gemini}/config/hooks.json`（及各 Antigravity 配置目录的 `hooks.json`）、`${CLAUDE_CONFIG_DIR:-~/.claude}/settings.json` 和 `${CODEX_HOME:-~/.codex}/hooks.json` 中移除指向本仓库 `hooks/pretool_guard.py` 或 `hooks/posttool_delegate_nudge.py` 的回调条目，并保留你自己的其他第三方 hook；`$RSTACK_HOME/state/hooks/` 与 `$RSTACK_HOME/config/guard_rules.json` 可按需清理。
