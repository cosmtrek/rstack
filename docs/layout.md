# 目录

```
skills/
  agent-lead/
    SKILL.md                 判断依据、跨宿主用法和边界
    DESIGN.md                每条规则的来由与异构路由设计
    config.example.json      私有配置示例（lead 参考项、各环节 cli/model/effort、异构切换）
    references/              契约模板、固定约束信封、方案评审、审查、汇报格式
    scripts/dispatch.sh      派发：自动识别当前 Lead，拼工作区快照 + 契约 + 固定约束，跑 codex/agy/claude 并自动记账
    scripts/ledger.py        台账：auto / note / stats（含 --by-lead）/ efficiency（三端主会话 token 占比）/ list
    scripts/timing.py        三端主会话派发时机与结果、委派提醒阈值回放、长读漏派检测
    ledger/retro.md          委派复盘记录模板
  agent-retro/
    SKILL.md                 八步流程（含委派效果与效率盘点）
    DESIGN.md                方法论和踩过的坑
    config.example.json      扫描配置示例（常用 CLI、流程领域表、技能目录和别名）
    references/tune.md       评估复盘本身
    scripts/scan.py          扫描三端会话与委派台账，产出指标、样本、turns.tsv
    scripts/skill_stats.py   技能盘点：清单、按会话的触发统计、处理建议候选（scan.py 调用）
    scripts/turn.py          看一次介入或漏派会话之前那一回合的轨迹
    scripts/agy_log.py       agy 会话记录的只读解析（scan.py / turn.py / ledger.py / timing.py 共用）
    scripts/replay.py        反事实重放 + 模型裁判
    scripts/tune_due.py      判断这期要不要评估复盘本身
    scripts/rstack_paths.py  私有目录约定、输出目录不进仓库的护栏
    replays/examples/        回放题格式示例
    ledger/                  改动台账、调整记录模板
  agent-memory/
    SKILL.md                 记忆查询、分级核验、纠错回流及维护
    DESIGN.md                增量提炼、存量复核、凭证过滤及事务发布
    scripts/                 会话读取、提炼、归并、存量复核（review.py）和 rstack-memory CLI
    prompts/                 三阶段 JSON 协议（distill / consolidate / review）
    systemd/                 每日 service 和 timer
    tests/                   单元测试
    config.example.json      私有配置示例
hooks/
  pretool_guard.py           PreToolUse 守卫（读私有规则，没有就用内置示例，带自测）
  guard_rules.example.json   守卫规则格式示例
  posttool_delegate_nudge.py 连续只读 N 次注入委派提醒（三端只读口径共用）
  install_hooks.py           合并进 Claude Code 设置
global/AGENTS.example.md     配合三个技能的全局约定示例
docs/                        设计框架图（gen_diagrams.py 生成）、安装配置和目录说明
scripts/check_public.sh      提交前脱敏检查（也是 pre-commit hook）
install.sh                   软链安装三个技能到 Claude Code / Codex / agy、清理旧软链、初始化 $RSTACK_HOME、装 pre-commit
```
