---
name: bot-retro
description: 定期复盘 T3 Code bot 的派活链路（用户原话 → bot 转述 → 子线程执行 → bot 验收 → 用户），读 bots.sqlite 和 statev2.sqlite，跑固定指标，在异常样本处还原整条链路做归因，把问题分成「机制层 bug（交给 t3code 修）」和「约束 / 流程层补丁（改 bot role、For workers 段、共享技能）」，经用户确认后落地并记账，下期回填效果。用户说 /bot-retro、「复盘下 bot」「看看 bot 派活有什么问题」「bot 最近转述得怎么样」，或想知道某个 bot 为什么老要返工时使用。
argument-hint: "[起始时间，默认接上期的 until] [--bot 名字]"
---

# bot-retro：bot 派活复盘

`$BR` = 本技能目录（一般是 `~/.claude/skills/bot-retro/` 或 `~/.codex/skills/bot-retro/`，按实际安装目录取值）。
`$RSTACK_HOME` = 私有根目录（默认 `~/.rstack`）。`$BOT_RETRO_DIR` = 复盘目录（默认 `$RSTACK_HOME/bot-retro`）。
每期一个 `<年>-W<周>/` 子目录，跨期的 `metrics.jsonl` 和台账 `ledger/changes.md` 放在 `$BOT_RETRO_DIR`（台账格式见本技能的 `ledger/`）。
配置在 `$RSTACK_HOME/config/bot-retro.json`（`BOT_RETRO_CONFIG` 可指定别的文件，格式见 `config.example.json`）。
T3 数据目录默认 `${T3CODE_HOME:-~/.t3}/userdata`，可用 `T3_USERDATA` 或配置的 `t3_userdata` 改。方法论的来由见 `DESIGN.md`。

和 `weekly-retro` 的分工：weekly-retro 看 agent 怎么用工具；bot-retro 看一个 agent（bot）把用户的话转给另一个 agent（子线程）时，
中间丢了什么、加了什么、传坏了什么。两边的补丁不重复提。

## 原则

- **怪链路，不怪模型。** 结论要落到链路的某一跳：原话 → 转述 → 传输 → 执行 → 验收。「bot 没理解」不是结论，
  「派活里没写只改 fork、而这条约束只在三天前的聊天里」才是。
- **介入即失败。** 用户在 bot 聊天里纠正或推翻结果、追问进度、自己进子线程补话，子线程拒绝执行转来的指令，都算失败。
  用户拍板、补需求、改方向是正常推进，不算失败。
- **机制先于约束。** 能在 t3bot / t3code 里修掉的（传输、附件、批准凭证、回合失败），不靠给 bot 加规则绕过去；
  机制修好之前可以加一条临时规则，标明「机制修好后删」。
- **不让被复盘的 bot 复盘自己。** 复盘在独立的 Claude / Codex 会话里跑；bot 的 role 只能由用户批准后改。

## 1. 回填上期

首期从最近七天开始，跳过回填。以后读上一期 `retro.md` 和 `$BOT_RETRO_DIR/ledger/changes.md` 里「待验证」的条目，用本期证据判定有效、无效或仍待验证：

- 比 `metrics.json` 的 `rates_per_10_dispatches` 和 `rates_per_100_user_msgs`，不比绝对数，每期派活量差别很大。
- 机制层条目：先确认 t3code 那边修了没有、本机升级到含修复的版本没有（`t3 --version` 或宿主的版本命令），没升级就记「仍待验证」。
- 约束层条目：确认 role 改动已被用户批准（`metrics.json` 里各 bot 的 `role_changes_approved`、`role_changes_pending`、`role_has_workers`），再看对应指标。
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
  - 配置漂移：各 bot 的 `bot_model`、`bot_options`、`thread_model`、`role_chars`，以及 role 变更的审批情况 `role_changes_approved` / `_pending` / `_rejected`。和上期不一样的，在 `retro.md` 里写一句。
- **介入以人工判读为准**：正则只是预标注。通读 `turns.tsv`（用户发给 bot 的全部消息），把纠正、推翻、追问挑出来，没标签的也要看；
  `retro.md` 记判读后的数。漏掉的说法补进配置的 `user_corr` / `user_obs`；只有换个环境也成立的通用说法才改 `scan.py` 的内置正则。

## 3. 找异常样本

把 `samples.md`、`chains.tsv` 和判读过的 `turns.tsv` 合起来，列出本期失败点，同一根因的合并成一条：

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
5. **下沉**：如果没人提醒，哪一层应该自动把这件事做对。按第 5 步的桶写。

## 5. 分诊与选药

每条发现归入一个桶，按表里从上到下的优先级选落地方式：

| 桶 | 典型症状 | 落地位置 | 谁来改 |
|---|---|---|---|
| 机制层 | 参数名漏进正文、内联代码被 shell 吞掉、截图带不进子线程、重复派发、回合失败或不回复、子线程无法确认批准来自用户 | t3code / t3bot 的修复：按 `references/mechanism-brief.md` 写 brief | 维护 t3code 的人或线程，用户确认后再派 |
| 约束层 · worker | 子线程交付不带证据、没在目标环境看效果、不按规范自审 | bot role 的 `## For workers` 段：每次 `thread start` / `--fresh` 都会注入给子线程 | 用户在 bot 聊天里批准 |
| 约束层 · bot | 替用户做设计决定、写死数值、原话被翻译、漏隐含约束、转达批准不带原话、不验收就转述 | bot role 的规则（`role add`） | 用户在 bot 聊天里批准 |
| 流程层 | 碎片化追加导致规格漂移、派活结构不稳定、同类任务每次重新摸索 | 共享技能或 bot workspace 里的技能（例如派活模板、何时用 `--fresh` 重写完整规格） | 用户确认后改技能 |
| 配置层 | bot 本体模型或思考等级不够、并发上限、每日回合预算 | 只给建议和依据（本期数据） | 用户自己改 |

- **规则要短、可检查。** 一条规则一句话，写清楚「什么时候、做什么」，不带具体事例；事例留在 `retro.md`。
  例：「派活时先逐字引用用户原话（保留原语言），再写上下文；用户没说过的类名、数值、文案只能写在『建议，可推翻』一节。」
- **机制层 bug 没修好之前**，可以同时提一条临时约束（例如「派活文本里不要用反引号」），台账里标「临时」，机制修好后的那一期删掉。
- 只出现一次、看不出规律的，写进 `retro.md` 的「观察」，下期再出现再升级成补丁。

## 6. 给用户确认

一张表给出每条发现：五跳卡摘要、桶、落地位置、改动原文（规则全文或 brief 标题）、验收指标和预期方向。**每期最多 5 条**，
按「预估减少的返工或介入次数 × 能生效的把握」排序；把握看补丁挂在哪：机制修复 > For workers 段 > role 规则 > 技能正文。
用户逐条采纳、修改或驳回，不要先改再问。用户本期已经自己处理掉的，标「已处理」，记入台账等下期验证。

不用确认、直接做的只有：复盘记录和指标（`retro.md`、`metrics.jsonl`、台账回填）、扫描脚本的口径修正。

## 7. 落地

- **role 改动**：bot 的 role 只能经用户批准修改。两种方式任选，先问用户：
  - 把规则原文交给用户，让用户自己发给 bot（「把这条加进你的 role」），bot 会发起审批；
  - 用户同意后，用 bot 自带的 CLI 发起：`<T3 userdata>/bots/bin/t3bot --bot <bot id> role add "<规则>"`；整段替换用 `role edit -` 从 stdin 读。
    这只会在 bot 聊天里生成一条待批准的问题，用户批准后才生效。`## For workers` 段需要整段替换 role，替换前先 `role` 读出当前全文，只改那一段。
- **机制层**：按 `references/mechanism-brief.md` 在本期目录写 `mechanism/<短名>.md`，证据只写线程短 id、计数和截短的片段。用户确认后，
  交给维护 t3code 的人或线程（例如负责 t3code 的 bot，或在 t3code 项目里新开线程）。本技能不直接改 t3code 代码。
  brief 要进公开仓库的 issue / PR 时，先按公开仓库的脱敏口径处理：不带本机路径、bot id、内部项目名和用户原话全文。
- **技能改动**：共享技能改仓库里的源文件；bot workspace 里的技能由 bot 自己维护，把改动原文交给用户转达。
- 每条采纳的补丁在台账写清验收：哪个指标、预期方向、下期怎么判。需要回放的（例如派活模板），从本期样本里挑一条用户原话，
  下期复盘时对照新派出的同类线程看是否满足模板，不要为了回放专门让 bot 再派一次活。

## 8. 记账与汇报

- `retro.md`（本期目录）：扫描范围、判读后的介入数、发现（含五跳卡摘要）、用户决定（包括被驳回的和理由）、观察。
- `metrics.json` 加上 `week` 字段，追加到 `$BOT_RETRO_DIR/metrics.jsonl`。
- `$BOT_RETRO_DIR/ledger/changes.md`：每条改动一行，写明桶、落地位置、判断指标，状态填「待验证」；被驳回的也记一行。
- 简短汇报：上期改动的效果、本期主要发现、落地了什么、需要用户自己做的事（批准 role 改动、转交机制层 brief、升级 t3code）。

## 节奏

建议每周一次，或某个 bot 累计派出约 30 个子线程时做一次。可以给 bot 加一条 routine 只做提醒（「该做 bot-retro 了」），
复盘本身仍在独立会话里跑。
