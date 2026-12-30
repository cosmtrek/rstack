# 安装与配置

[English](../../docs/setup.md) | 中文

## install.sh 做了什么

- **软链技能**：`agent-lead`、`agent-retro`、`agent-memory` 同时装到 agy 的 `~/.gemini/config/skills`、Codex 的 `~/.codex/skills` 和 Claude Code 的 `~/.claude/skills`。
  已有同名技能时跳过，不覆盖。遵循 `GEMINI_HOME`、`CODEX_HOME`、`CLAUDE_CONFIG_DIR`；`AGY_SKILL_DIR` / `CODEX_SKILL_DIR` / `CLAUDE_SKILL_DIR` 可指定其他目录，设为空字符串就跳过相应宿主的技能链接。将 `AGY_SKILL_DIR` 或 `CODEX_SKILL_DIR` 设为空也会跳过对应的记忆授权。
- **清理旧软链**：已从仓库移除或改名的技能（如 `bot-retro`、`claude-lead`），只要软链指向本仓库就自动删掉。
- **初始化私有目录** `$RSTACK_HOME`（默认 `~/.rstack`，权限 700），见下文「公开与私有」。
- **装提交前脱敏检查**：给本仓库装 git pre-commit hook；已有别的 pre-commit 时只提示不覆盖。
- `--hooks`：把 `hooks/` 里的守卫和委派提醒合并进 Antigravity 的 `hooks.json` 和 Claude Code 的 `settings.json`，并在 `${CODEX_HOME:-~/.codex}/hooks.json` 存在时把 `PreToolUse` 命令守卫合并进去，已有设置会在修改前备份。技能目录变量不控制 hook。单独安装时，可用 `python3 hooks/install_hooks.py --agy`、`--claude` 或 `--codex` 选择宿主，用 `AGY_CONFIG_DIRS` 指定 Antigravity hook 配置目录。
- 记忆相关的授权见下文 [agent-memory](#agent-memory)。

扫描和派发使用内置默认配置。要定制模型组合或补充规则，把各 `*.example.*` 复制进 `$RSTACK_HOME/config/` 再改。

## 语言支持

介绍和设计文档提供中英双语版本，技能指令以英文单源维护。部分脚本 CLI 参数、台账枚举、内部标记和诊断输出仍使用中文。请原样保留文档标明的协议字面量。

`scan.py` 内置的用户介入和助手自我纠正正则主要匹配中文。复盘英文会话前，建议先把[示例配置](../../skills/agent-retro/config.example.json)复制到 `$RSTACK_HOME/config/agent-retro.json` 并按需调整英文正则，减少用户介入漏计。助手自我纠正仍由内置正则识别。

## 环境变量

| 变量 | 作用 | 默认 |
|---|---|---|
| `AGENT_LEAD_CONFIG` | `agent-lead` 配置文件（配 `lead` 参考项和各环节 `cli`/`model`/`effort`） | `$RSTACK_HOME/config/agent-lead.json` |
| `CLI` / `MODEL` / `EFFORT` / `SERVICE_TIER` | 单次 `dispatch.sh` 覆盖执行后端（`agy`/`codex`/`claude`）、模型、推理强度、codex 服务档 | 读取 `agent-lead.json` 或内置默认 |
| `LEAD_CLI` / `LEAD_MODEL` | 覆盖本次记账与异构评审识别的当前主会话宿主与模型 | 从会话环境自动识别，回退 `agent-lead.json` |
| `TIMEOUT` | 单次派发超时（秒） | 配置 `timeout` 或 1800 |
| `DELEGATE_WRITABLE` | 派发时长期放行的可写目录（可改配在 `agent-lead.json` 的 `writable_dirs`） | 无 |
| `NUDGE_THRESHOLD` | 委派提醒阈值（连续只读次数），达到两倍阈值时升级 | 25 |
| `RSTACK_HOME` | 私有根目录：配置、复盘产物、运行日志 | `~/.rstack` |
| `RSTACK_RULES` | 守卫规则文件 | `$RSTACK_HOME/config/guard_rules.json`，没有就用内置示例 |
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
| `agent-lead` 执行后端（`dispatch.sh`） | ✅ 只读无状态阶段（侦察 / 方案评审 / 代码审查 / 独立评估） | ✅ 全阶段，含沙箱施工与 `RESUME` 续派 | ✅ 只读无状态阶段（侦察 / 方案评审 / 代码审查 / 独立评估） |
| [`agent-retro`](../../skills/agent-retro/SKILL.md) 技能 | ✅ 安装到 `~/.gemini/config/skills` | ✅ | ✅ |
| [`agent-memory`](../../skills/agent-memory/SKILL.md) 技能与 `rstack-memory` | ✅ `settings.json` 放行 `note`/`find`/`report` 和记忆目录读权限 | ✅ 便条目录加入 `writable_roots` | ✅ |
| 全局约定（手动链到同一份源文件） | ✅ `~/.gemini/GEMINI.md` | ✅ `~/.codex/AGENTS.md` | ✅ `~/.claude/CLAUDE.md` |
| 记忆夜间扫描 | ✅ 排除子代理、深度未知的会话暂缓 | ✅ | ✅ |
| `scan.py` / `turn.py` / `ledger.py` / `timing.py` 读会话 | ✅ `ag:`（排除 `nesting_depth > 0` 子代理与派发会话） | ✅ `cx:`（区分交互主会话与无头派发） | ✅ `cl:` |
| `replay.py` 回放 | ✅ | ✅ | ✅ |
| hooks（守卫、委派提醒） | ✅ `run_command` 守卫、`PostToolUse` 计数 + `PreInvocation` 注入提醒 | ✅ `hooks.json` 实时运行 `PreToolUse` 命令守卫；只读计数口径供 `timing.py`/`scan.py` 共用 | ✅ 实时执行 |

代码盲审使用 `REVIEW_BASE=<ref>`，默认走高推理档的 Codex `astra`。方案评审和独立评估默认使用 agy `gemini-4-carbon-medium`，Lead 为 agy 时改用高推理档的 Codex `astra`。

三端发起的回放都由 Codex 执行。Codex 方案评审和代码审查使用只读沙箱并关闭审批。Codex 侦察与独立评估（`STAGE=评估`）用 `workspace-write` 沙箱将产物写入指定的 run 目录，任务对仓库文件只读。Antigravity 的只读任务走默认自动审批，结束后比对工作区。Claude Code 的只读任务禁用编辑工具并拒绝权限请求。

默认模型取决于本机安装的 CLI 和已登录账号可用的模型。仅安装 Codex 时，可把 `skills/agent-lead/config.example.json` 复制到 `$RSTACK_HOME/config/agent-lead.json`，将 `stages.design` 和 `stages.eval` 及其 `alt_when_same_cli_as_lead` 备选路由的 `cli` 均设为 `codex`。选择账号可用的模型，并核对实际路由的模型族与 Lead 不同。

agy 的会话从 `<brain>/<conversationId>/.system_generated/logs/transcript_full.jsonl`（没有就读 `transcript.jsonl`）读，
工作区和子代理层级从 brain 上一层的 `conversation_summaries.db` 只读取（缺失时照常扫描，只是覆盖统计里没有工作区、不排除子代理）。
默认扫 `${GEMINI_HOME:-~/.gemini}/*/brain`；别的宿主（如 T3 Code）放在别处的 brain 目录，用 `AGY_BRAIN_DIRS` 或私有 `agent-lead.json` / `agent-retro.json` 的 `agy_brain_dirs` 补上（`ledger.py` 与 `timing.py` 默认已包含 `~/.t3/userdata/providers/antigravity/*/antigravity-acp/brain`）。

## agent-memory

- 安装器把 `rstack-memory` 链入 `~/.local/bin`，建好 `$RSTACK_HOME/memory/inbox/`。
- 把 inbox 加进 Codex 全局 `writable_roots`（先备份 `config.toml`），若 Antigravity CLI 配置目录存在，备份已有的 agy `settings.json` 并加上 `rstack-memory note`/`find`/`report` 的放行和记忆目录读权限，
  让 Codex 和 agy 也能查记忆、记便条和递交漂移纠错；交互式 agent 通常只写 inbox。正式记忆由 `rstack-memory` 的受管流程发布和维护，可由定时任务运行，也可由维护者手动执行 `run`、`review`、`revert`、`rescan`。全局约定的接入段落见 [`global/AGENTS.example.md`](global/AGENTS.example.md)。
- `--memory-timer` 安装每日 03:30 的 systemd 用户定时单元，首次安装时把包含 Node 的 PATH 写入 `${XDG_CONFIG_HOME:-~/.config}/rstack/memory.env`，以便服务找到 fnm 或 nvm 安装的 Codex。在 Linux 上安装后，启用并检查定时器。

  ```bash
  systemctl --user daemon-reload
  systemctl --user enable --now rstack-memory.timer
  systemctl --user list-timers rstack-memory.timer
  journalctl --user -u rstack-memory.service
  ```

  macOS 或其他无 systemd 的环境可自行用 launchd 或 cron 调度 `rstack-memory run`。自定义 `XDG_CONFIG_HOME` 或 `RSTACK_HOME` 时，须让服务单元的 `EnvironmentFile` 与 `RSTACK_HOME` 对应实际安装路径。随附服务默认读取 `%h/.config/rstack/memory.env`。
- 把 `skills/agent-memory/config.example.json` 复制到 `$RSTACK_HOME/config/agent-memory.json` 定制模型、预算、复核配额/冷却期、会话来源、排除目录和别名；在任意评测或临时目录放置 `.no-memory` 文件也可跳过扫描。
- 常用命令：`rstack-memory find [--here | --topic <项目>] [--global] <词…>` 检索，`note <内容>` 记便条，`report <条目> --reason <原因> [--evidence <依据>]` 提交漂移纠错，`run --dry-run` / `review --dry-run` 预览，`run --no-review` 仅跑增量，`review [--topic <项目>] [--force]` 手动复核，`status` 查看状态，`revert <batch|条目>` 撤回，`rescan <batch>` 重读该批次里没发布条目的会话，`run --since <起点> --until <日期>` 按时间顺序回放历史。

## 公开与私有

本仓库是公开的，只放**通用机制和修复**；和你的环境绑定的东西一律放私有目录 `$RSTACK_HOME`：

```
$RSTACK_HOME/
  config/
    agent-lead.json     派发配置：lead 参考模型、各阶段默认 cli/model/effort、异构评审切换、writable_dirs
    agent-retro.json    scan.py 配置：常用 CLI、流程领域表、ID 形状、补充的介入说法、agy_brain_dirs、技能盘点的 skill_dirs / skill_aliases
    agent-memory.json   记忆配置：模型、预算、会话来源、别名
    guard_rules.json    守卫规则（有它就不用内置示例），格式见 hooks/guard_rules.example.json
    envelope.local.md   派发信封的本机红线，自动接在 references/envelope.md 后面
    denylist.txt        check_public.sh 额外拦截的敏感词（项目名、内部域名……），一行一个
  agent-retro/          复盘产物：<年>-W<周>/、metrics.jsonl、ledger/、replays/
  memory/               全局记忆库（git）和 inbox/
  state/
    delegate/           agent-lead 台账 records.jsonl 和每次派发的产物 runs/
    hooks/              hook 命中日志 hits.jsonl、委派提醒计数 nudge/
```

- **判断放哪**：只对你的环境成立的规则、默认模型偏好、正则、事例写进 `$RSTACK_HOME`；换一个人的环境也成立的机制改进和 bug 修复才改仓库。
- **提交前必须跑脱敏检查**：`bash scripts/check_public.sh`（检查暂存区；`--all` 查全部，也可以传文件名）。拦本机绝对路径、IP、邮箱、UUID、
  长十六进制串、常见密钥前缀、当前用户名和主机名、`denylist.txt` 里的词，以及私有文件名；确属误报的行加 `check-public:ignore`。
- **防误写入**：`scan.py`、`replay.py` 的输出目录落在仓库里会直接报错；`.gitignore` 也忽略了复盘产物和 `*.local.*`。
- **本地存储与模型调用**：扫描会读本机所有项目的 Antigravity（agy）、Codex 和 Claude Code 会话，报告可能含消息原文、命令、路径和环境标识；
  复盘、回放和裁判用的模型会看到相应的样本、题面和回答。hook 日志只记统计字段。
- **夜间记忆和预览会调用模型**。当有任务进入模型阶段时，夜间任务及 `run --dry-run`、`review --dry-run` 会经配置的 Codex CLI 发送筛选后的会话摘录、便条、已有记忆或复核证据，并消耗提供商的 token。记忆流程在发送前按模式过滤凭证，仍可能漏掉秘密或其他敏感内容。需要将会话内容留在本机时，使用 `.no-memory` 或配置排除项。该过滤仅覆盖记忆流程，委派和回放通过各自的输入路径发送内容。
- 仓库里的 `ledger/` 和 `replays/examples/` 只是模板，自己的记录放 `$RSTACK_HOME/agent-retro`。

## 从旧版升级

- `claude-lead` 改名为 `agent-lead`：重跑 `bash install.sh` 会自动清掉指向本仓库的 `claude-lead` 旧软链，并把 `agent-lead` 链入 Antigravity（agy）、Codex 和 Claude Code；运行状态目录 `$RSTACK_HOME/state/delegate/` 保持不变，历史 `records.jsonl` 无需搬迁（旧记录的 Lead 自动归为 `claude（旧）`），技能盘点自动把旧名归并到 `agent-lead`。按需复制 `skills/agent-lead/config.example.json` 到 `$RSTACK_HOME/config/agent-lead.json`。
- 旧路径（`~/notes/retro`、`~/.local/state/agent-delegate`、`~/.local/share/agent-delegate/runs`、`~/.local/state/agent-hooks`、
  `$AGENT_RETRO_DIR/config.json`）不再读取，需要历史数据就自己挪进对应目录（`config.json` 改名 `agent-retro.json`，`runs/` 挪到 `state/delegate/runs/`）。
- `weekly-retro` 改名为 `agent-retro`：删掉旧技能软链后重跑 `install.sh`；`$RSTACK_HOME/retro/` 挪到 `$RSTACK_HOME/agent-retro/`，
  `config/retro.json` 改名 `config/agent-retro.json`，`RETRO_DIR` / `RETRO_CONFIG` 改成 `AGENT_RETRO_DIR` / `AGENT_RETRO_CONFIG`。旧名的复盘会话仍会被识别并排除。
- `bot-retro` 已移除：重跑 `install.sh` 会清掉指向本仓库的旧软链；`$RSTACK_HOME/bot-retro/` 和 `config/bot-retro.json` 不再使用，可自行删除或保留备查。
