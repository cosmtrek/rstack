---
name: bot-retro
description: 定期复盘 T3 Code bot 的派活链路（用户原话 → bot 转述 → 子线程执行 → bot 验收 → 用户），读 bots.sqlite 和 statev2.sqlite，跑固定指标，在异常样本处还原整条链路做归因，把问题分成「机制层 bug（交给 t3code 修）」和「约束 / 流程层补丁（改 bot Instructions、把通用研发规范下沉到全局或项目规则、共享技能）」，每条标明是共性（多个 / 所有 bot）还是单 bot 问题，经用户逐条确认后由复盘会话直接调用 t3bot 改目标 bot（Instructions 改动直接生效）并记账，下期回填效果；顺带只读体检各 bot 的 workspace（Instructions、memory、技能、事项），找出误写在 bot 里、该下沉的研发 / 验证规范，给出整理建议。用户说 /bot-retro、「复盘下 bot」「看看 bot 派活有什么问题」「bot 最近转述得怎么样」，或想知道某个 bot 为什么老要返工、想「体检下 bot 的 workspace」时使用。
argument-hint: "[起始时间，默认接上期的 until] [--bot 名字]"
---

# bot-retro：bot 派活复盘

`$BR` = 本技能目录（一般是 `~/.claude/skills/bot-retro/` 或 `~/.codex/skills/bot-retro/`，按实际安装目录取值）。
`$RSTACK_HOME` = 私有根目录（默认 `~/.rstack`）。`$BOT_RETRO_DIR` = 复盘目录（默认 `$RSTACK_HOME/bot-retro`）。
每期一个 `<年>-W<周>/` 子目录，跨期的 `metrics.jsonl` 和台账 `ledger/changes.md` 放在 `$BOT_RETRO_DIR`（台账格式见本技能的 `ledger/`）。
配置在 `$RSTACK_HOME/config/bot-retro.json`（`BOT_RETRO_CONFIG` 可指定别的文件，格式见 `config.example.json`）。
T3 数据目录默认 `${T3CODE_HOME:-~/.t3}/userdata`，可用 `T3_USERDATA` 或配置的 `t3_userdata` 改。方法论的来由见 `DESIGN.md`。

按 T3 Code 0.1.14 起的 bot 结构写（旧数据脚本也能读，见 `scripts/bot_data.py` 开头）：bot 的规则是 `<bot 目录>/instructions.md`（旧版叫 role），
`t3bot instructions add|edit -` **直接生效、不出审批卡片**；派活时服务把整份 Instructions 带给子线程，旧的 `## For workers` 小节不再特殊。
memory 是 `workspace/memory/` 下每个话题一个 `.md`（frontmatter 有 name / description / type），`MEMORY.md` 是服务生成的索引，由隐藏的 memory 线程维护；旧的 memory 表和 `notes/` 已迁移进来。
`全局规则` = `$RSTACK_HOME/global/AGENTS.md`（`~/.claude/CLAUDE.md`、`~/.codex/AGENTS.md` 链到它），`项目规则` = 项目根的 `AGENTS.md` / `CLAUDE.md`。

和 `agent-retro` 的分工：agent-retro 看 agent 怎么用工具；bot-retro 看一个 agent（bot）把用户的话转给另一个 agent（子线程）时，
中间丢了什么、加了什么、传坏了什么。两边的补丁不重复提。

## 原则

- **怪链路，不怪模型。** 结论要落到链路的某一跳：原话 → 转述 → 传输 → 执行 → 验收。「bot 没理解」不是结论，
  「派活里没写只改 fork、而这条约束只在三天前的聊天里」才是。
- **介入即失败。** 用户在 bot 聊天里纠正或推翻结果、追问进度、自己进子线程补话，子线程拒绝执行转来的指令，都算失败。
  用户拍板、补需求、改方向是正常推进，不算失败。
- **机制先于约束。** 能在 t3bot / t3code 里修掉的（传输、附件、批准凭证、回合失败），不靠给 bot 加规则绕过去；
  机制修好之前可以加一条临时规则，标明「机制修好后删」。
- **先分范围再选药。** 每条发现都标「共性」（跨多个 bot 或所有 bot）还是「单 bot」（写明哪个 bot）。共性问题落到所有 bot 共用的位置
  （机制修复、全局规则、共享技能、批量给所有 bot 发同一条 Instructions 改动），单 bot 问题只改那个 bot，不把一个 bot 的毛病变成所有 bot 的规则。
- **规范放在所有线程都读得到的地方。** 研发 / 验证规范（怎么验收 UI、跑哪些检查、提交前查什么）对用户直接开的线程同样适用，写进全局或项目规则；
  bot 的 Instructions 只留管家调度规则（并发、worktree、settle、合入 / 发版口令、巡检、派活方式）。只写在 bot 里的规范只约束 bot 派的线程，
  同一件事两种线程做法不一样，用户就分不清该信哪个。
- **不让被复盘的 bot 复盘自己。** 复盘在独立的 Claude / Codex 会话里跑；bot 的 Instructions 只按用户逐条确认过的补丁改。

## 1. 回填上期

首期从最近七天开始，跳过回填。以后读上一期 `retro.md` 和 `$BOT_RETRO_DIR/ledger/changes.md` 里「待验证」的条目，用本期证据判定有效、无效或仍待验证：

- 比 `metrics.json` 的 `rates_per_10_dispatches` 和 `rates_per_100_user_msgs`，不比绝对数，每期派活量差别很大。
- 机制层条目：先确认 t3code 那边修了没有、本机升级到含修复的版本没有（`t3 --version` 或宿主的版本命令），没升级就记「仍待验证」。
- 约束层条目：确认改动还在——Instructions 规则看 `instructions.md`（或 `t3bot --bot <id> instructions`）里有没有、有没有被 bot 自己改掉（`metrics.json` 的 `instructions_direct_edits`），
  下沉条目看全局 / 项目规则文件里还在、bot 里那份已删（`workspace.json` 里对应建议消失）；旧版走审批的 role 改动看 `role_changes_approved` / `_pending`。再看对应指标。
- 针对的场景本期没出现（比如本期没有 UI 任务），记「仍待验证」，不要因为指标没变坏就记有效。判定为无效的，分析原因，作为本期发现。

## 2. 收集数据

- 开始前告诉用户扫描范围：本机所有 bot（或 `--bot` 指定的），窗口内派出的子线程，以及 bot 聊天记录。产物含用户原话、派活原文和命令，只留在私有目录。
- **指标**：`python3 -I "$BR/scripts/scan.py" --since <起点> --until <终点>`。窗口接上期 `metrics.jsonl` 最后一行的 `until`，`--until` 要写明：子线程按创建时间取，子线程消息也截到 `until`，所以重跑得到同样的数；`until` 之后的追加留给下一期。
  先看输出里的子线程数（含跨回合推断原话的 `from_user_inferred`）、`excluded_retro_threads`，以及 `total.flags.unmatched_threads`：对不上 t3bot 命令的派活拿不到原话，超过一两条就先修 `bot_data.py`
  （多半是 t3bot 的调用方式变了），再往下做。
- 关注这些（含义和口径见 `DESIGN.md` 的对照表）：
  - 机制层信号：`flag_leak`（参数名漏进正文）、`swallowed` / `shell_risk`（内联代码被 shell 吞掉 / 命令里有会被展开的字符）、
    `imgs_dropped`（用户发了图，子线程没收到）、`duplicate_dispatches`、各 bot 的 `bot_turn_failed` / `bot_turn_no_reply` / `t3bot_cmd_failed`；
  - 转述信号：`median_expansion`（派活长度 / 原话长度）、`avg_kept_original`（原话逐字保留比例）、`translated`、`tokens_added`（bot 自己加的类名、像素、色值）；
  - 返工和介入：`followups`、`corr_forwarded`、`user_direct`、`refusal`、`approval_no_quote`、`unverified`，以及 bot 聊天里的 `user_corr_pre` / `user_obs_pre`。
  - 范围：`metrics.json` 的 `scope.signals` 给每个信号标了 `all`（扫到的 bot 都有）/ `multi`（≥2 个）/ `single`（只有一个），附各 bot 命中数；
    `dominant` 非空说明虽然多个 bot 都有，但一个 bot 占了八成以上，多半按单 bot 处理。`samples.md` 每节标题后的〔〕、终端汇总也带同样的标注。
    这只是按命中数的预标注，派活量不同的 bot 要结合各自的 `rates_per_10_dispatches` 看。
  - 配置漂移：各 bot 的 `bot_model`、`bot_options`、`thread_model`、`role_chars`（Instructions 字符数，键名沿用旧称）、`memory_entries` / `memory_index_bytes`，
    以及窗口内 bot 自己跑的 `instructions_direct_edits`（新版直接生效，用户没盯着就改了规则，要看改了什么）。和上期不一样的，在 `retro.md` 里写一句。
- **workspace 体检**：`python3 -I "$BR/scripts/workspace.py"`（`--bot` 同上），只读检查每个 bot 的 Instructions、memory、`skills/` 和 items，
  并拿全局规则、bot 派活涉及项目的项目规则做比对；产物 `workspace.md` / `workspace.json` 写进本期目录。看这几类建议：
  - **下沉**（本节重点）：Instructions 里每条规则被分成「调度」「研发规范」「混合」。研发规范（截图 / 视觉验收、测试、lint、提交规范、脱敏……）
    建议下沉到全局或项目规则（点名了项目、或 bot 的子线程八成以上在一个项目里时给出项目规则路径）；混合的（例如「UI 改完要截图，确认后再合入发版」）
    建议拆开，验收规范下沉、「确认后再合入」这个调度口令留下；已经和全局 / 项目规则里的条款字面重合的，提示从 bot 里删掉重复那份。
    memory 里的「应使用 / 需先 / 必须」这类经验写法、私有技能里基本是研发规范的，按同样口径提示；多个 bot 都写了近似规范的，在「跨 bot」里提示直接进全局。
  - Instructions：接近 20000 字符上限、还留着旧版 `## For workers` 小节、夹带路径 / ID / 版本号这类事实（应进 memory）、疑似重复或冲突、
    bot 自己跑的 `instructions add|edit` 失败；
  - memory：`MEMORY.md` 索引占 12KB 上限的比例、不在索引里的条目、单个条目超过 16KB（memory 线程写出的超长条目会被回滚，它实际改不了）、
    缺 name / description 或 description 只是标题（索引里看不出何时该读）、迁移时合并成一份的旧 facts 太多该按话题拆、
    像用户长期规则的条目、过期日期和时效词（reference 类快照只汇总一句）、memory_log 里被回滚或被标记的改动；
  - `notes/`、memory 表：只在旧版没迁移时出现；
  - `skills/`：多个 bot 都有的私有技能（适合升为共享技能）、和共享技能同名、没有 description、窗口内没被提到过或引用的路径已不存在（疑似失效）、
    私有 + 共享超过 packet 能列的 40 个；
  - items：open / waiting 很久没更新的僵尸事项，附关联子线程状态。
  这些都是预标注：脚本不删改任何东西，分类靠关键词，下沉判断以人工为准。确认是问题的，Instructions 和下沉的进第 6 步确认表（按第 5 步分桶），
  其它的列进 `retro.md` 的「workspace 整理」，由用户决定让 bot 自己整理（在聊天里说一句；memory 由 bot 的 memory 线程改，说「记住 / 忘掉 / 改正」即可）还是手动处理。
- **介入以人工判读为准**：正则只是预标注。通读 `turns.tsv`（用户发给 bot 的全部消息），把纠正、推翻、追问挑出来，没标签的也要看；
  `retro.md` 记判读后的数。漏掉的说法补进配置的 `user_corr` / `user_obs`；只有换个环境也成立的通用说法才改 `scan.py` 的内置正则。

## 3. 找异常样本

把 `samples.md`、`chains.tsv` 和判读过的 `turns.tsv` 合起来，列出本期失败点，同一根因的合并成一条，每条标上范围：
「共性·所有 bot」「共性·跨多个 bot（列出是哪几个）」或「单 bot：<名字>」。先抄 `samples.md` 的预标注，归因后再修正：
根因在 t3bot / t3code 机制、或者在所有 bot 共享的派活方式上，即使本期只在一个 bot 上出现，也按共性处理并注明「本期只见于 <bot>」；
根因在某个 bot 自己的 Instructions、记忆或负责的项目上，即使命中数分散也按单 bot 处理。

- 用户纠正或推翻了子线程的结果（看 `corr_forwarded`，也要看用户直接说「不对」而 bot 没转发的）；
- 用户自己进子线程补话（`user_direct`），或子线程拒绝执行（`refusal`）；
- 追加 ≥3 次的线程（`followups`），看规格是不是在漂；
- 机制层信号的每一条，先核实是不是误报（`chain.py` 看命令原文）。

`chains.tsv` 还能看出「派活很长但没出问题」的线程。膨胀比高本身不是问题，bot 带进去的上下文（分支、规范、记忆）是它的价值；
要找的是膨胀出来的部分里有多少是 bot 替用户做的决定。

## 4. 链路归因

用 `python3 -I "$BR/scripts/chain.py" <线程短 id> ...` 还原整条链路：用户原话（带图片数）、bot 跑的命令、子线程收到的每条消息、子线程的最终回复，
以及之后用户在 bot 聊天里说了什么。一次可以传多个。链路长的（追加很多次、子线程跑了几十轮）派出去读，只回传一张五跳卡，
派给谁按全局委派约定（例如 `claude-lead`）。

**五跳卡**：

1. **原话**：用户逐字说了什么、发了几张图、之前聊天里有没有相关的隐含约束（只改 fork、要真机验收、某个审美方向）。
2. **转述**：bot 派出去的和原话比，**漏了**什么（隐含约束、判断依据）、**加了**什么（用户没说过的设计决定、数值、方案）、**变了**什么（语言、语气、图片变成文字描述）。
3. **传输**：子线程实际收到的和 bot 命令里写的一致吗（参数名、反引号、截断、重复派发、追加是否只给了增量）。
4. **执行与验收**：子线程交付时有没有证据（截图、目标环境实测）；bot 转给用户前有没有检查，还是原样转述再问「满意吗」。
5. **落点**：如果没人提醒，哪一层应该自动把这件事做对。按第 5 步的桶写；是研发 / 验证规范的，写明进全局规则还是哪个项目的规则。
6. **范围**：共性还是单 bot，依据是什么（几个 bot 出现、根因在共享层还是这个 bot 自己的配置）。

## 5. 分诊与选药

每条发现归入一个桶，按表里从上到下的优先级选落地方式；同一个桶里，范围决定落到哪里：

| 桶 | 典型症状 | 落地位置 | 谁来改 |
|---|---|---|---|
| 机制层 | 参数名漏进正文、内联代码被 shell 吞掉、截图带不进子线程、重复派发、回合失败或不回复、子线程无法确认批准来自用户 | t3code / t3bot 的修复：按 `references/mechanism-brief.md` 写 brief | 维护 t3code 的人或线程，用户确认后再派 |
| 约束层 · 下沉 | 子线程交付不带证据、没在目标环境看效果、不按规范自审；或体检发现研发 / 验证规范只写在 bot 的 Instructions、memory、私有技能里 | 全局规则（`$RSTACK_HOME/global/AGENTS.md`）或项目规则（项目根 `AGENTS.md` / `CLAUDE.md`），再从 bot 里删掉那份 | 用户确认后：全局规则由复盘会话直接改（私有文件）；项目规则按项目的提交流程改（在项目里开线程或交给负责该项目的 bot） |
| 约束层 · bot | 替用户做设计决定、写死数值、原话被翻译、漏隐含约束、转达批准不带原话、不验收就转述、并发 / settle / 发版口令没守 | bot 的 Instructions（`instructions add`） | 用户逐条确认后由 `apply.py` 直接改（直接生效） |
| 流程层 | 碎片化追加导致规格漂移、派活结构不稳定、同类任务每次重新摸索 | 共享技能或 bot workspace 里的技能（例如派活模板、何时用 `--fresh` 重写完整规格） | 用户确认后改技能 |
| 配置层 | bot 本体模型或思考等级不够、并发上限、每日回合预算 | 只给建议和依据（本期数据） | 用户自己改 |

**留在 bot 还是下沉**：问一句「用户不经过 bot、自己开一个线程做同样的活，这条还该成立吗？」成立就下沉，只和 bot 怎么管活有关就留下。

| 留在 bot 的 Instructions（管家调度） | 下沉到全局 / 项目规则（研发 / 验证规范） |
|---|---|
| 负责哪些事、默认在哪个项目开线程 | UI / 视觉改动怎么验收（截图、对照设计规范、桌面和移动都看） |
| 并发度、worktree / 分支的开法和清理 | 跑哪些检查、怎么跑（heavy、远端检查机、typecheck、lint） |
| 执行线程汇报后什么时候 settle | 提交 / PR 规范、提交前脱敏检查 |
| 用户口令的含义（「合入」「合入发版」）、要不要反问 | 某个项目的组件、样式、依赖约定（写进那个项目的规则） |
| 巡检、routine、上游同步的节奏和取舍 | 什么时候停下来问用户（适用于所有 agent 的写进全局） |
| 派活怎么写（引用原话、建议可推翻、何时 `--fresh`） | 高风险操作前的通用确认（全局已有就删 bot 里那份） |

混合的一句拆开写：验收规范下沉，bot 只留「验收通过才合入 / 发版」这类门槛。下沉的规则写法跟全局规则文件的语言和格式走（例如全局约定是英文就写英文）。

范围 → 落地点：

| 范围 | 约束层 · bot（Instructions） | 约束层 · 下沉 | 流程层（技能） | 机制层 |
|---|---|---|---|---|
| 共性·所有 bot | 同一条改动批量发给所有 bot（`targets: "all"`） | 全局规则；各 bot 里重复的那份一起删 | 共享技能 `<T3 userdata>/bots/skills/<名字>/SKILL.md`，所有 bot 每回合都能看到 | 一份 brief，影响面写「所有 bot」 |
| 共性·跨多个 bot | 只发给出问题的那几个 bot；若根因是共享的派活方式，按所有 bot 处理 | 同上 | 同上；只和某类任务有关的，可以只给相关 bot 写 workspace 技能 | 同上 |
| 单 bot | 只改这个 bot 的 Instructions | 只和这个 bot 负责的项目有关就进那个项目的规则，否则仍进全局（规范不分 bot） | 这个 bot 的 workspace 技能 `<T3 userdata>/bots/<bot id>/workspace/skills/<名字>/` | brief 里写明只在这个 bot 的用法下触发 |

- **规则要短、可检查。** 一条规则一句话，写清楚「什么时候、做什么」，不带具体事例；事例留在 `retro.md`。
  例：「派活时先逐字引用用户原话（保留原语言），再写上下文；用户没说过的类名、数值、文案只能写在『建议，可推翻』一节。」
- **机制层 bug 没修好之前**，可以同时提一条临时约束（例如「派活文本里不要用反引号」），台账里标「临时」，机制修好后的那一期删掉。
- 只出现一次、看不出规律的，写进 `retro.md` 的「观察」，下期再出现再升级成补丁。

## 6. 给用户确认

一张表给出每条发现：范围（共性·所有 bot / 共性·跨多个 bot / 单 bot：<名字>）、五跳卡摘要、桶、落地位置和目标 bot、改动原文（规则全文或 brief 标题）、验收指标和预期方向。**每期最多 5 条**，
按「预估减少的返工或介入次数 × 能生效的把握」排序；把握看补丁挂在哪：机制修复 > 全局 / 项目规则 > Instructions 规则 > 技能正文。
用户逐条采纳、修改或驳回（包括改范围：「这条只给 X」「这条所有 bot 都加」），不要先改再问。
确认后把采纳的约束层 / 流程层补丁写成本期目录的 `patches.json`（格式见 `scripts/apply.py` 开头），每条带 `scope`、`targets`，用户确认过的标 `"confirmed": true`，第 7 步据此直接发给 bot。
Instructions 改动没有 T3 侧审批，用户在这一步的逐条确认就是唯一的审批，所以确认表里要给出改动原文和改哪几个 bot。用户本期已经自己处理掉的，标「已处理」，记入台账等下期验证。

不用确认、直接做的只有：复盘记录和指标（`retro.md`、`metrics.jsonl`、台账回填）、扫描脚本的口径修正。全局 / 项目规则文件的改动也要先确认。

## 7. 落地

- **直接发给 bot，不让用户转述。** 用户确认补丁清单后，由复盘会话调用 bot 自带的 t3bot CLI 修改，用户不用再把规则复制给 bot：
  1. 预演：`python3 -I "$BR/scripts/apply.py" <本期目录>/patches.json`，列出每条补丁发给哪些 bot、跑哪条 t3bot 命令、Instructions 前后的差异。
     把预演结果给用户过一眼（目标 bot 对不对、共性的是不是发给了所有 bot）。
  2. 执行：加 `--apply`，只执行 `"confirmed": true` 的补丁；`--only B1,D1` 只发其中几条。
  3. 结果追加在本期目录的 `applied.jsonl`，改前的整份 Instructions 备份在 `backup/`；台账状态记「已生效，待验证」。
- **Instructions 改动**（约束层 · bot）：`apply.py` 调 `<T3 userdata>/bots/bin/t3bot --bot <bot id>`，文本一律走 stdin、不经 shell：
  - 加规则用 `instructions-add`（旧名 `role-add` 也认）；同一 bot 的多条补丁叠成一份，单条追加用 `instructions add -`，否则 `instructions edit -` 整份替换。
  - 删规则用 `instructions-drop`（给出要删的整行），主要用在下沉之后删 bot 里重复的那份。
  - **新版直接生效，没有审批卡片**，也不再有 For workers 段（`workers` 类补丁会被拒绝）。补丁带 `why` 时，改完用 `t3bot say` 在那个 bot 的聊天里说明改了什么、为什么，
    用户在聊天里看得到，也能让 bot 改回去；误改时用 `backup/` 里的版本 `instructions edit -` 恢复。
  - 共性补丁 `targets: "all"` 一次发给所有 bot；单 bot 补丁的 `scope` 必须是 `single` 且只有一个目标，脚本会拦住对不上的。
- **下沉**（约束层 · 下沉）：先改规则文件，再删 bot 里那份。
  1. 全局规则：复盘会话按确认的原文直接改 `$RSTACK_HOME/global/AGENTS.md`（私有文件，所有 agent 共用；按它已有的语言和小节写，放进最贴近的小节）。
  2. 项目规则：在项目仓库里改 `AGENTS.md` / `CLAUDE.md`，按那个项目的提交流程走（例如交给负责该项目的 bot 或在项目里开线程，别在复盘会话里直接提交别的仓库）；公开仓库按脱敏口径写。
  3. 规则文件改好后，用 `instructions-drop` 删掉 bot Instructions 里那条；在 memory 里的，让 bot 说一句「这条已写进全局 / 项目规则，从记忆里删掉」交给 memory 线程；私有技能里的，改技能正文。
  4. 下期重跑 `workspace.py`，对应的下沉建议应消失。
- **技能改动**（流程层）：t3bot 没有写技能的命令，技能就是文件。共性的写共享技能目录（`kind: shared-skill`），单 bot 的写那个 bot 的 workspace 技能（`kind: bot-skill`）；
  `apply.py --apply` 直接写入，覆盖前备份到本期目录 `backup/`，下一回合起 bot 就能看到。技能没有 T3 侧审批，用户确认补丁清单就是审批，所以只在确认后执行。
  仓库里维护的共享技能（例如本仓库的技能）改仓库源文件，不走这条路。
- t3 服务没在跑、t3bot 报错时，把失败的条目和规则原文列给用户，退回到让用户自己发给 bot（「把这条加进你的 Instructions」）。
- **机制层**：按 `references/mechanism-brief.md` 在本期目录写 `mechanism/<短名>.md`，证据只写线程短 id、计数和截短的片段。用户确认后，
  交给维护 t3code 的人或线程（例如负责 t3code 的 bot，或在 t3code 项目里新开线程）。本技能不直接改 t3code 代码。
  brief 要进公开仓库的 issue / PR 时，先按公开仓库的脱敏口径处理：不带本机路径、bot id、内部项目名和用户原话全文。
- 每条采纳的补丁在台账写清验收：哪个指标、预期方向、下期怎么判。需要回放的（例如派活模板），从本期样本里挑一条用户原话，
  下期复盘时对照新派出的同类线程看是否满足模板，不要为了回放专门让 bot 再派一次活。

## 8. 记账与汇报

- `retro.md`（本期目录）：扫描范围、判读后的介入数、发现、用户决定（包括被驳回的和理由）、观察。发现按范围分两节：
  「共性问题」（每条写涉及哪些 bot 或「所有 bot」）在前，「单 bot 问题」按 bot 分小节在后；每条带五跳卡摘要、落地点和是否已经发起（`applied.jsonl` 里的结果）。
- `retro.md` 加一节「workspace 整理」：体检里确认过的建议和用户的决定；下期重跑 `workspace.py`，对比 `workspace.json` 看是否处理了。
- `metrics.json` 加上 `week` 字段，追加到 `$BOT_RETRO_DIR/metrics.jsonl`。
- `$BOT_RETRO_DIR/ledger/changes.md`：每条改动一行，写明范围（共性 / 单 bot 及目标 bot）、桶、落地位置（下沉的写规则文件路径）、判断指标，状态填「已生效，待验证」；被驳回的也记一行。
- 简短汇报：上期改动的效果、本期主要发现、落地了什么（改了哪些 bot 的 Instructions、哪些规范下沉到了哪个规则文件）、需要用户自己做的事（转交机制层 brief、项目规则的提交、升级 t3code）。

## 节奏

建议每周一次，或某个 bot 累计派出约 30 个子线程时做一次。可以给 bot 加一条 routine 只做提醒（「该做 bot-retro 了」），
复盘本身仍在独立会话里跑。
