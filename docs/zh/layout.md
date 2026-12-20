# 目录

[English](../../docs/layout.md) | 中文

```text
README.md                    项目介绍
LICENSE                      MIT 许可证
.gitignore                   忽略私有配置和生成产物
.github/workflows/check.yml  文档、脱敏、单元测试及语法检查
skills/
  agent-lead/
    SKILL.md                 判断依据、跨宿主用法和边界
    DESIGN.md                每条规则的来由与异构路由设计
    config.example.json      私有配置示例（lead 参考项、各环节 cli/model/effort、异构切换）
    references/              契约模板、固定约束信封、方案评审、审查、汇报格式
    scripts/dispatch.sh      派发：自动识别当前 Lead，拼工作区快照 + 契约 + 固定约束，跑 codex/agy/claude 并自动记账
    scripts/ledger.py        台账：auto / note / stats（含 --by-lead）/ efficiency（三端主会话 token 占比）/ list
    scripts/timing.py        三端主会话派发时机与结果、委派提醒阈值回放、长读漏派检测
    tests/                   单元测试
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
    replays/README.md        回放格式与流程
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
  README.md                  hook 安装与用法
  pretool_guard.py           PreToolUse 守卫（读私有规则，没有就用内置示例，带自测）
  guard_rules.example.json   守卫规则格式示例
  posttool_delegate_nudge.py 连续只读 N 次注入委派提醒（三端只读口径共用）
  install_hooks.py           合并 hook 到 Antigravity（hooks.json）与 Claude Code（settings.json）
global/
  AGENTS.example.md          配合三个技能的全局约定示例
docs/
  setup.md, layout.md        安装配置和目录说明
  gen_diagrams.py            架构图生成器
  *.svg                      英文架构图
  zh/
    README.md, setup.md, layout.md
    hooks/README.md
    global/AGENTS.example.md
    *.svg                    中文架构图
    skills/                  技能设计文档和回放说明的中文副本
scripts/
  check_public.sh            提交前脱敏检查（也是 pre-commit hook）
  check_docs_i18n.py         只读双语文档检查
AGENTS.md                    仓库文档维护与验收约定（英文）
install.sh                   软链安装三个技能到 Claude Code / Codex / agy、清理旧软链、初始化 $RSTACK_HOME、装 pre-commit
```

## 双语维护

- 维护 9 对中英介绍与设计文档、共 8 张 SVG。英文保留原路径，中文放在 `docs/zh/`。成对的 Markdown 文档均在一级标题下保留双向语言切换条。
- 技能指令（`SKILL.md`）、契约模板（`references/`）、台账模板（`ledger/`）和提示词（`prompts/`）统一维护英文单源。中文文档链接到已有中文副本，英文单源文件和脚本链接回原路径。
- 在 [gen_diagrams.py](../gen_diagrams.py) 中维护两套图文案，运行 `python3 docs/gen_diagrams.py` 一次生成两套 SVG。
