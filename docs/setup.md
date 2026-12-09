# 安装与配置

## install.sh 做了什么

- **软链技能**：`claude-lead` 依赖 Claude Code 主会话，只装到 `~/.claude/skills`；`agent-retro`、`agent-memory` 同时装到
  `~/.claude/skills`、`~/.codex/skills` 和 agy 的 `~/.gemini/config/skills`。已有同名技能时跳过，不覆盖。
  遵循 `CLAUDE_CONFIG_DIR`、`CODEX_HOME`、`GEMINI_HOME`；`CLAUDE_SKILL_DIR` / `CODEX_SKILL_DIR` / `AGY_SKILL_DIR` 可指定其他目录，设为空字符串就跳过那一边。
- **清理旧软链**：已从仓库移除的技能（如 `bot-retro`），以及旧版装到 Codex 的 `claude-lead`，只要软链指向本仓库就删掉。
- **初始化私有目录** `$RSTACK_HOME`（默认 `~/.rstack`，权限 700），见下文「公开与私有」。
- **装提交前脱敏检查**：给本仓库装 git pre-commit hook；已有别的 pre-commit 时只提示不覆盖。
- `--hooks`：把 `hooks/` 里的守卫和委派提醒合并进 Claude Code 设置，先备份。
- 记忆相关的授权见下文 [agent-memory](#agent-memory)。

扫描和 hook 开箱可用。要定制，把各 `*.example.*` 复制进 `$RSTACK_HOME/config/` 再改。

## 环境变量

| 变量 | 作用 | 默认 |
|---|---|---|
| `MODEL` / `EFFORT` / `SERVICE_TIER` | dispatch.sh 用的 codex 模型、推理强度、服务档 | codex 配置 / medium / codex 默认 |
| `DESIGN_REVIEW_MODEL` | 方案评审（`STAGE=评审`）的模型；写 codex 模型就走 codex，没有 agy 时设 `astra` | `gemini-4-carbon-medium`（agy） |
| `TIMEOUT` | 单次派发超时（秒） | 1800 |
| `DELEGATE_WRITABLE` | 派发时长期放行的可写目录（CLI 登录态、构建缓存） | 无 |
| `NUDGE_THRESHOLD` | 委派提醒阈值（连续只读次数） | 25 |
| `RSTACK_HOME` | 私有根目录：配置、复盘产物、运行日志 | `~/.rstack` |
| `RSTACK_RULES` | 守卫规则文件 | `$RSTACK_HOME/config/guard_rules.json`，没有就用内置示例 |
| `AGENT_RETRO_DIR` | 复盘记录目录 | `$RSTACK_HOME/agent-retro` |
| `AGENT_RETRO_CONFIG` | scan.py 配置文件 | `$RSTACK_HOME/config/agent-retro.json` |
| `AGY_BRAIN_DIRS` | scan.py / turn.py 额外扫描的 agy brain 目录，冒号分隔，支持通配符 | 无（默认已扫 `${GEMINI_HOME:-~/.gemini}/*/brain`） |
| `AGY_SKILL_DIR` | install.sh 安装 agy 技能的目录，空字符串跳过 | `${GEMINI_HOME:-~/.gemini}/config/skills` |
| `REPLAY_MODEL` | 回放和裁判用的模型 | codex 默认 |
| `MEMORY_MODEL` | 记忆提炼用的模型 | 见 `agent-memory` 配置 |

## 支持的 harness

| 技能 / 组件 | Claude Code | Codex | Antigravity（agy） |
|---|---|---|---|
| `claude-lead` | ✅ 主会话（派发给 codex） | ➖ 不安装：它本身就是执行者 | ➖ 不安装 |
| `agent-retro` 技能 | ✅ | ✅ | ✅ 安装到 `~/.gemini/config/skills` |
| `agent-memory` 技能与 `rstack-memory` | ✅ | ✅ 便条目录加入 `writable_roots` | ✅ `settings.json` 放行 `note`/`find` 和记忆目录读权限 |
| 全局约定（手动链到同一份源文件） | ✅ `~/.claude/CLAUDE.md` | ✅ `~/.codex/AGENTS.md` | ✅ `~/.gemini/GEMINI.md` |
| 记忆夜间扫描 | ✅ | ✅ | ✅ 排除子代理、深度未知的会话暂缓 |
| `scan.py` / `turn.py` 读会话 | ✅ `cl:` | ✅ `cx:` | ✅ `ag:`，排除子代理会话（`nesting_depth > 0`） |
| `replay.py` 回放 | ✅ 回放执行者是 Codex，与发起方无关 | ✅ | ✅ |
| hooks（守卫、委派提醒） | ✅ | ➖ | ➖ |

agy 的会话从 `<brain>/<conversationId>/.system_generated/logs/transcript_full.jsonl`（没有就读 `transcript.jsonl`）读，
工作区和子代理层级从 brain 上一层的 `conversation_summaries.db` 只读取（缺失时照常扫描，只是覆盖统计里没有工作区、不排除子代理）。
默认扫 `${GEMINI_HOME:-~/.gemini}/*/brain`；别的宿主放在别处的 brain 目录，用 `AGY_BRAIN_DIRS` 或私有 `agent-retro.json` 的 `agy_brain_dirs` 补上。

## agent-memory

- 安装器把 `rstack-memory` 链入 `~/.local/bin`，建好 `$RSTACK_HOME/memory/inbox/`。
- 把 inbox 加进 Codex 全局 `writable_roots`（先备份 `config.toml`），给 agy 的 `settings.json` 加上 `rstack-memory note`/`find` 的放行和记忆目录读权限，
  让 Codex 和 agy 也能查记忆、记便条；正式记忆只由定时任务写。全局约定的接入段落见 `global/AGENTS.example.md`。
- `--memory-timer` 安装每日 03:30 的 systemd 用户定时单元，安装后需显式启用。首次安装时生成 `~/.config/rstack/memory.env`，
  写入包含 node 的 PATH（systemd 用户单元默认找不到 fnm / nvm 装的 codex）。
- 把 `skills/agent-memory/config.example.json` 复制到 `$RSTACK_HOME/config/agent-memory.json` 定制模型、预算、会话来源和别名。
- 常用命令：`rstack-memory run --dry-run` 预览差异，`status` 查看状态，`revert <batch|条目>` 撤回，`rescan <batch>` 重读该批次里没发布条目的会话，
  `run --since <起点> --until <日期>` 按时间顺序回放历史。

## 公开与私有

本仓库是公开的，只放**通用机制和修复**；和你的环境绑定的东西一律放私有目录 `$RSTACK_HOME`：

```
$RSTACK_HOME/
  config/
    agent-retro.json    scan.py 配置：常用 CLI、流程领域表、ID 形状、补充的介入说法、agy_brain_dirs、技能盘点的 skill_dirs / skill_aliases
    agent-memory.json   记忆配置：模型、预算、会话来源、别名
    guard_rules.json    守卫规则（有它就不用内置示例），格式见 hooks/guard_rules.example.json
    envelope.local.md   派发信封的本机红线，自动接在 references/envelope.md 后面
    denylist.txt        check_public.sh 额外拦截的敏感词（项目名、内部域名……），一行一个
  agent-retro/          复盘产物：<年>-W<周>/、metrics.jsonl、ledger/、replays/
  memory/               全局记忆库（git）和 inbox/
  state/
    delegate/           claude-lead 台账 records.jsonl 和每次派发的产物 runs/
    hooks/              hook 命中日志 hits.jsonl、委派提醒计数 nudge/
```

- **判断放哪**：只对你的环境成立的规则、正则、事例写进 `$RSTACK_HOME`；换一个人的环境也成立的机制改进和 bug 修复才改仓库。
- **提交前必须跑脱敏检查**：`bash scripts/check_public.sh`（检查暂存区；`--all` 查全部，也可以传文件名）。拦本机绝对路径、IP、邮箱、UUID、
  长十六进制串、常见密钥前缀、当前用户名和主机名、`denylist.txt` 里的词，以及私有文件名；确属误报的行加 `check-public:ignore`。
- **防误写入**：`scan.py`、`replay.py` 的输出目录落在仓库里会直接报错；`.gitignore` 也忽略了复盘产物和 `*.local.*`。
- **数据只留本机**：扫描会读本机所有项目的 Claude Code、Codex 和 agy 会话，报告可能含消息原文、命令、路径和环境标识；
  复盘、回放和裁判用的模型会看到相应的样本、题面和回答。hook 日志只记统计字段，不存命令原文。
- 仓库里的 `ledger/` 和 `replays/examples/` 只是模板，自己的记录放 `$RSTACK_HOME/agent-retro`。

## 从旧版升级

- 旧路径（`~/notes/retro`、`~/.local/state/agent-delegate`、`~/.local/share/agent-delegate/runs`、`~/.local/state/agent-hooks`、
  `$AGENT_RETRO_DIR/config.json`）不再读取，需要历史数据就自己挪进对应目录（`config.json` 改名 `agent-retro.json`，`runs/` 挪到 `state/delegate/runs/`）。
- `weekly-retro` 改名为 `agent-retro`：删掉旧技能软链后重跑 `install.sh`；`$RSTACK_HOME/retro/` 挪到 `$RSTACK_HOME/agent-retro/`，
  `config/retro.json` 改名 `config/agent-retro.json`，`RETRO_DIR` / `RETRO_CONFIG` 改成 `AGENT_RETRO_DIR` / `AGENT_RETRO_CONFIG`。旧名的复盘会话仍会被识别并排除。
- `bot-retro` 已移除：重跑 `install.sh` 会清掉指向本仓库的旧软链；`$RSTACK_HOME/bot-retro/` 和 `config/bot-retro.json` 不再使用，可自行删除或保留备查。
