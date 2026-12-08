# rstack

四个让 coding agent「越用越准」的技能，加上配套的 hook。从一套日常在用的个人技能里抽出来，只留框架和思路。

| 技能 | 一句话 | 解决什么问题 |
|---|---|---|
| [`claude-lead`](skills/claude-lead/SKILL.md) | Claude 当主管，codex 当执行者 | 主会话上下文最贵，却把大量时间花在翻文件、跑测试上 |
| [`agent-retro`](skills/agent-retro/SKILL.md) | 每周复盘会话记录，把 agent 的错误变成环境资产 | 同样的错这周纠正了，下周换个会话还会再犯 |
| [`bot-retro`](skills/bot-retro/SKILL.md) | 定期复盘 T3 Code bot 的派活链路，分开修机制和补约束 | bot 转述时丢原话、加私货、传坏字符，派出去的活总要微调 |
| [`agent-memory`](skills/agent-memory/SKILL.md) | 把各 agent 会话里已确认的事实和决定归入全局记忆 | 不同 agent 之间缺少共同的历史决定和偏好 |

两者是一个闭环：claude-lead 每次派发都记账；agent-retro 每周扫描所有会话、在失败拐点归因，产出的补丁（hook、脚本、技能、约定）
反过来改进包括 claude-lead 在内的整个环境。bot-retro 把同样的思路用到 bot 派活上：多出来的那一跳「转述」单独复盘。

## claude-lead：Claude 当主管，codex 当执行者

<p align="center"><img src="docs/claude-lead.svg" alt="claude-lead 设计框架：Claude 主会话判断、写契约、复核、交付，codex 侦察、施工和审查，agy 在拍板前做方案评审，每轮记账、复盘、调整；契约分七栏" width="100%"></p>

- **委派省的是缓存读**：主会话的开销大头不是输出，而是上下文越大、轮数越多就越贵的缓存读。所以要移出去的是读文件和调试的轮次。
- **执行者看清楚，主管想清楚**：流水线是「侦察 → 拍板 → 施工 → 审查」，审查由另一个模型只读完成、主管逐条裁决后交回原会话修，实现只在想清楚之后才派。
- **返工几乎都是契约的锅**：最常见的是范围画窄。契约按栏写，每栏语义固定；没核实过的规则写成待核假设，不写成硬不变量。
- **按时机触发，hook 兜底**：技能描述写「什么任务、什么时刻该派」，不指望模型事先估出工作量；连续只读太多时 hook 再提醒一次。

设计取舍和每条规则的来由见 [DESIGN.md](skills/claude-lead/DESIGN.md)。

## agent-retro：把 agent 的错误变成环境资产

<p align="center"><img src="docs/agent-retro.svg" alt="agent-retro 设计框架：八步每周复盘循环，失败点经拐点四问卡分诊到感知、动作、反馈三层，动态补丁优先，并用一组跨期比率指标观测" width="100%"></p>

- **怪环境，不怪模型**：结论要落到「那一刻缺了什么信号、多了什么噪音、哪个工具误导了它」。
- **介入即失败**：用户纠正或追问进度，都说明环境有缺陷；拍板、补需求不算。
- **只做有复利的修补，先看轨迹再动手**；能做成 hook、脚本的不写成文档。
- **补丁要能验收**：每条配一道只读回放题，全新会话、不给提示，看能否自己做对。
- **复盘本身也被复盘**：每两期看一次介入率、改动有效率、动静比、hook 误拦率和采纳率。

方法论和踩过的坑见 [DESIGN.md](skills/agent-retro/DESIGN.md)。

## bot-retro：复盘 bot 的派活链路

用 T3 Code 的 bot（`t3bot`）派活时，用户的话要先经 bot 转述再交给子线程。这一跳会丢东西（原话、截图、隐含约束），
也会加东西（bot 替用户做的设计决定），还会传坏东西（shell 拼接吞掉反引号、参数名漏进正文）。

- **怪链路，不怪模型**：从 bots.sqlite 和 statev2.sqlite 还原「原话 → 转述 → 传输 → 执行 → 验收」，归因落到具体某一跳。
- **机制先于约束**：传输、附件、批准凭证这类问题交给 t3code 修；修好前才用临时规则绕过。
- **约束按入口排序**：全局 / 项目规则（所有线程都读，不管是不是 bot 派的）> bot 的 Instructions（派活时整份带给子线程）> 技能正文；
  通用的研发 / 验证规范下沉到全局或项目规则，Instructions 只留管家调度规则，免得用户直接开的线程和 bot 派的线程行为不一致。
- **分清共性和单 bot**：每条发现标明是所有 / 多个 bot 都有，还是只在某个 bot 上；共性的落到共享技能或批量改所有 bot，单 bot 的只改它。
- **确认后直接发给 bot**：用户逐条确认补丁清单后，复盘会话用 t3bot 直接改目标 bot 的 Instructions（新版直接生效，没有审批卡片，所以只发确认过的），不用再复制转述。
- **不让被复盘的 bot 复盘自己**：在独立会话里跑，bot 只负责提醒。

链路模型、问题模式和指标的对照表见 [DESIGN.md](skills/bot-retro/DESIGN.md)。

## agent-memory · 跨 agent 全局记忆

<p align="center"><img src="docs/agent-memory.svg" alt="agent-memory 设计框架：每晚收集 Claude、Codex、agy 会话和便条，经收集、提炼、整理、发布四步写入私有 git 记忆库，三家 agent 通过同一份全局约定按需读取；条目分 user、feedback、project、reference 四类" width="100%"></p>

每日增量扫描 Claude Code、Codex 和 agy 会话，经凭证过滤后提炼已确认的事实、偏好和决定。私有记忆库在 `$RSTACK_HOME/memory`，优先级低于全局约定、仓库现状和 agent 自身记忆。

- 浏览时读顶层 `MEMORY.md` 和 `projects/<当前仓库名>/MEMORY.md`，再按需打开条目。顶层列出 `global/` 条目和项目入口，项目索引列出方向及同目录条目。
- `rstack-memory find <词>` 返回标题、触发条件与路径，`rstack-memory note <内容>` 提交待整理的条目。
- `rstack-memory run --dry-run` 预览差异，`rstack-memory status` 查看状态，`rstack-memory revert <batch|条目>` 撤回，`rstack-memory rescan <batch>` 重读该批次里没发布条目的会话，`rstack-memory run --since <起点> --until <日期>` 按时间顺序回放历史。
- 安装器把 CLI 链入 `~/.local/bin`，建好 `$RSTACK_HOME/memory/inbox/`，并把它加进 Codex 全局 `writable_roots`（先备份 `config.toml`），给 agy 的 `settings.json` 加上 `rstack-memory note`/`find` 的放行和记忆目录读权限，让 Codex 和 agy 也能查记忆、记便条；正式记忆仍只由定时任务写。全局约定的接入段落见 `global/AGENTS.example.md`。运行 `bash install.sh --hooks --memory-timer` 可同时安装 hook 和每日 03:30 的 systemd 用户定时单元。单元安装后需显式启用。
- 可将 `skills/agent-memory/config.example.json` 复制到 `$RSTACK_HOME/config/agent-memory.json` 定制模型、预算、会话来源和别名。用 `MEMORY_MODEL` 覆盖模型名。定时任务从 `~/.config/rstack/memory.env` 读取环境；`--memory-timer` 首次安装时会生成它，写入包含 node 的 PATH（systemd 用户单元默认找不到 fnm / nvm 装的 codex）。

## 支持的 harness

| 技能 / 组件 | Claude Code | Codex | Antigravity（agy） |
|---|---|---|---|
| `claude-lead` | ✅ 主会话（派发给 codex） | ➖ 不安装：它本身就是执行者 | ➖ 不安装 |
| `agent-retro` 技能 | ✅ | ✅ | ✅ 安装到 `~/.gemini/config/skills` |
| `agent-memory` 技能与 `rstack-memory` | ✅ | ✅ 便条目录加入 `writable_roots` | ✅ 安装到 `~/.gemini/config/skills`，`settings.json` 放行 `note`/`find` 和记忆目录读权限 |
| 全局约定（含记忆用法，手动链到同一份源文件） | ✅ `~/.claude/CLAUDE.md` | ✅ `~/.codex/AGENTS.md` | ✅ `~/.gemini/GEMINI.md` |
| 记忆夜间扫描 | ✅ | ✅ | ✅ 排除子代理、深度未知的会话暂缓 |
| `bot-retro` 技能 | ✅ | ✅ | ➖ 不安装（bot 本体不复盘自己） |
| `scan.py` / `turn.py` 读会话 | ✅ `cl:` | ✅ `cx:` | ✅ `ag:`，排除子代理会话（`nesting_depth > 0`） |
| `replay.py` 回放 | ✅ 回放执行者是 Codex，与发起方无关 | ✅ | ✅ |
| hooks（守卫、委派提醒） | ✅ | ➖ | ➖ |

agy 的会话从 `<brain>/<conversationId>/.system_generated/logs/transcript_full.jsonl`（没有就读 `transcript.jsonl`）读，
工作区和子代理层级从 brain 上一层的 `conversation_summaries.db` 只读取（缺失时照常扫描，只是覆盖统计里没有工作区、不排除子代理）。
默认扫 `${GEMINI_HOME:-~/.gemini}/*/brain`；别的宿主（如 T3 Code 的 antigravity provider）放在别处的 brain 目录，
用 `AGY_BRAIN_DIRS`（冒号分隔）或私有 `agent-retro.json` 的 `agy_brain_dirs` 补上，支持 `~` 和通配符。

## 安装

需要 [Claude Code](https://docs.claude.com/en/docs/claude-code)、已登录的 [Codex CLI](https://github.com/openai/codex)、Python 3.9+、Bash 和 Git。
派发还需要 GNU coreutils 的 `timeout` 或 `gtimeout`（macOS：`brew install coreutils`）。
方案评审默认用已登录的 agy（Antigravity CLI）；没有 agy 时设 `DESIGN_REVIEW_MODEL=astra` 改走 codex。

```bash
bash install.sh            # 软链技能，已有同名技能时跳过
bash install.sh --hooks    # 可选：把 hook 合并进 Claude Code 设置，先备份
```

- 软链安装：`agent-retro` 装到 `~/.claude/skills`、`~/.codex/skills` 和 agy 的 `~/.gemini/config/skills`；`claude-lead` 依赖 Claude Code 主会话，
  只装到 `~/.claude/skills`（旧版装到 Codex 的那条软链会被清掉）。遵循 `CLAUDE_CONFIG_DIR`、`CODEX_HOME`、`GEMINI_HOME`；
  `CLAUDE_SKILL_DIR` / `CODEX_SKILL_DIR` / `AGY_SKILL_DIR` 可指定其他目录，设为空字符串就跳过那一边。
- 自动初始化私有目录 `$RSTACK_HOME`（默认 `~/.rstack`，权限 700），并给本仓库装提交前脱敏检查（git pre-commit hook，已有别的 pre-commit 时只提示不覆盖）。
- 把 [`global/AGENTS.example.md`](global/AGENTS.example.md) 里需要的规则合并进你的全局约定（Claude Code 读 `CLAUDE.md`，Codex 读 `AGENTS.md`，agy 读 `~/.gemini/GEMINI.md`），然后新开会话。
- 扫描和 hook 开箱可用。要定制，把示例复制进 `$RSTACK_HOME/config/` 再改（见下文「公开与私有」）。

常用环境变量：

| 变量 | 作用 | 默认 |
|---|---|---|
| `MODEL` / `EFFORT` / `SERVICE_TIER` | dispatch.sh 用的 codex 模型、推理强度、服务档 | codex 配置 / medium / codex 默认 |
| `DESIGN_REVIEW_MODEL` | 方案评审（`STAGE=评审`）的模型；写 codex 模型就走 codex | `gemini-4-carbon-medium`（agy） |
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
| `BOT_RETRO_DIR` | bot-retro 复盘目录 | `$RSTACK_HOME/bot-retro` |
| `BOT_RETRO_CONFIG` | bot-retro 配置文件 | `$RSTACK_HOME/config/bot-retro.json` |
| `T3_USERDATA` | bot-retro 读的 T3 Code userdata 目录 | `${T3CODE_HOME:-~/.t3}/userdata` |

## 上手

1. 在 Claude Code 里调用 `/claude-lead`，挑一个只需读文件的任务走一次派发，复核后用 `ledger.py note` 记账。
2. 调用 `/agent-retro`。首期看最近七天：先确认扫描覆盖范围，再从 `turns.tsv` 挑出需要修补的失败点。
3. 用合成题试跑回放，确认 Codex 能被调起：

   ```bash
   python3 -I skills/agent-retro/scripts/replay.py --example --out "$(mktemp -d)"
   ```

4. 之后每周复盘一次，每条采纳的补丁在 `$AGENT_RETRO_DIR/replays/` 写一道回放题。
5. 用 T3 Code bot 派活的，调用 `/bot-retro`；先单独跑一次扫描看数据能不能对上：

   ```bash
   python3 -I skills/bot-retro/scripts/scan.py --since <七天前的日期> --out "$(mktemp -d)"
   ```

## 公开与私有

本仓库是公开的，只放**通用机制和修复**；和你的环境绑定的东西一律放私有目录 `$RSTACK_HOME`（默认 `~/.rstack`）：

```
$RSTACK_HOME/
  config/
    agent-retro.json    scan.py 配置：常用 CLI、流程领域表、ID 形状，补充的介入说法 user_corr / user_obs / empty_ok、flow_skip、agy_brain_dirs
    guard_rules.json    守卫规则（有它就不用内置示例），格式见 hooks/guard_rules.example.json
    envelope.local.md   派发信封的本机红线，自动接在 references/envelope.md 后面
    bot-retro.json      bot-retro 配置：T3 数据目录、只扫哪些 bot、补充的介入说法和异常正则
    denylist.txt        check_public.sh 额外拦截的敏感词（项目名、内部域名……），一行一个
  agent-retro/          agent-retro 产物：<年>-W<周>/、metrics.jsonl、ledger/、replays/
  bot-retro/            bot-retro 产物：<年>-W<周>/（含 mechanism/ brief、patches.json、applied.jsonl）、metrics.jsonl、ledger/
  state/
    delegate/           claude-lead 台账 records.jsonl 和每次派发的产物 runs/
    hooks/              hook 命中日志 hits.jsonl、委派提醒计数 nudge/
```

- **判断放哪**：复盘里长出来的规则、正则、事例，只对你的环境成立的（某个 CLI、某个内部 ID、某个目录），写进 `$RSTACK_HOME`；
  换一个人的环境也成立的机制改进和 bug 修复，才改仓库。仓库里只保留 `*.example.*` 和去掉具体事例的说明。
- **提交前必须跑脱敏检查**：`bash scripts/check_public.sh`（检查暂存区；`--all` 查已跟踪和未被忽略的新文件，也可以传文件名）。拦本机绝对路径、IP、
  邮箱、UUID、64 位及以上十六进制串（宿主按安装生成的 hash 目录、sha256）、常见密钥前缀、当前用户名和主机名、`denylist.txt` 里的词，以及私有文件名。`install.sh` 会把它装成 pre-commit hook；
  确属误报的行加 `check-public:ignore`。
- **防误写入**：`scan.py`、`replay.py`（两个复盘技能的）输出目录落在 rstack 仓库里会直接报错；`.gitignore` 也忽略了复盘产物和 `*.local.*`。
- **数据只留本机**：agent-retro 扫描本机所有项目的 Claude Code、Codex 和 agy 会话，bot-retro 只读 T3 Code 的 bot 聊天和子线程消息，报告可能含消息原文、命令、路径和环境标识；
  复盘、回放和裁判用的模型会看到相应的样本、题面和回答。hook 日志只记规则、决定、会话标识等统计字段，不存命令原文。
- 仓库里的 `ledger/` 和 `replays/examples/` 只是模板，自己的记录放 `$RSTACK_HOME/agent-retro`。
- 从旧版升级：旧路径（`~/notes/retro`、`~/.local/state/agent-delegate`、`~/.local/share/agent-delegate/runs`、`~/.local/state/agent-hooks`、
  `$AGENT_RETRO_DIR/config.json`）不再读取，需要历史数据就自己挪进对应目录（`config.json` 改名 `agent-retro.json`，`runs/` 挪到 `state/delegate/runs/`）。
- 从 `weekly-retro` 改名升级：删掉旧技能软链（`~/.claude/skills`、`~/.codex/skills`、agy 技能目录下的 `weekly-retro`）后重跑 `install.sh`；
  私有数据 `$RSTACK_HOME/retro/` 挪到 `$RSTACK_HOME/agent-retro/`，`config/retro.json` 改名 `config/agent-retro.json`，
  环境变量 `RETRO_DIR` / `RETRO_CONFIG` 改成 `AGENT_RETRO_DIR` / `AGENT_RETRO_CONFIG`。旧名的复盘会话仍会被识别并排除。

## 目录

```
skills/
  claude-lead/
    SKILL.md                 判断依据和边界
    DESIGN.md                每条规则的来由
    references/              契约模板、固定约束信封、汇报格式
    scripts/dispatch.sh      派发：拼工作区快照 + 契约 + 固定约束，后台跑 codex（方案评审跑 agy），自动记账
    scripts/ledger.py        台账：note / stats / efficiency / list
    scripts/timing.py        派发时机与结果、委派提醒阈值回放
    ledger/retro.md          委派复盘记录模板
  agent-retro/
    SKILL.md                 八步流程
    DESIGN.md                方法论和踩过的坑
    config.example.json      扫描配置示例（常用 CLI、流程领域表）
    references/tune.md       评估复盘本身
    scripts/scan.py          扫描会话，产出指标、样本、turns.tsv
    scripts/turn.py          看一次介入之前那一回合的轨迹
    scripts/agy_log.py       agy 会话记录的只读解析（scan.py / turn.py 共用）
    scripts/replay.py        反事实重放 + 模型裁判
    scripts/tune_due.py      判断这期要不要评估复盘本身
    scripts/rstack_paths.py  私有目录约定、输出目录不进仓库的护栏
    replays/examples/        回放题格式示例
    ledger/                  改动台账、调整记录模板
  bot-retro/
    SKILL.md                 八步流程：扫描、链路归因、分诊（机制 / 约束 / 流程 / 配置）、确认、落地、记账
    DESIGN.md                链路模型、问题模式和指标对照、workspace 体检、口径局限
    config.example.json      配置示例（T3 数据目录、补充正则、体检阈值）
    references/mechanism-brief.md  交给 t3code 的机制层 brief 模板
    scripts/scan.py          只读扫描 bots.sqlite + statev2.sqlite，产出指标、链路表、样本、turns.tsv
    scripts/chain.py         还原一个子线程的完整派活链路
    scripts/apply.py         把确认过的补丁经 t3bot 改目标 bot 的 Instructions（直接生效，改前备份），或写共享 / bot 技能
    scripts/workspace.py     只读体检各 bot 的 Instructions / memory / skills / items，并找该下沉到全局或项目规则的研发规范
    scripts/bot_data.py      链路拼接的只读数据层（scan.py / chain.py / workspace.py 共用）
    ledger/changes.md        改动台账模板
  agent-memory/
    SKILL.md                 记忆查询、提交及维护
    DESIGN.md                增量、凭证过滤及事务发布
    scripts/                 会话读取、提炼、归并和 rstack-memory CLI
    prompts/                 两阶段 JSON 协议
    systemd/                 每日 service 和 timer
    config.example.json      私有配置示例
hooks/
  pretool_guard.py           PreToolUse 守卫（读私有规则，没有就用内置示例，带自测）
  guard_rules.example.json   守卫规则格式示例
  posttool_delegate_nudge.py 连续只读 N 次注入委派提醒
  install_hooks.py           合并进 Claude Code 设置
global/AGENTS.example.md     配合技能的全局约定示例
docs/                        README 里的设计框架图，由 gen_diagrams.py 生成
scripts/check_public.sh      提交前脱敏检查（也是 pre-commit hook）
install.sh                   软链安装到 Claude Code / Codex / agy（不覆盖已有的同名技能）、初始化 $RSTACK_HOME、装 pre-commit
```

技能里的规则是从一个具体环境里长出来的。搬到你的环境后，**按你自己的台账改**，别当成定律；环境相关的改动写进 `$RSTACK_HOME`。
