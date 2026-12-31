# 目录

[English](../../docs/layout.md) | 中文

```text
README.md                    项目介绍
LICENSE                      MIT 许可证
.gitignore                   忽略私有配置和生成产物
.github/workflows/check.yml  文档、脱敏、单元测试及语法检查
lib/
  rstack_shared/             路径护栏、会话发现与解析、工具分类的共享只读模块
  tests/                     使用合成数据的共享库单元测试
skills/
  agent-lead/
    SKILL.md                 判断依据、跨宿主用法和边界
    DESIGN.md                每条规则的来由与异构路由设计
    config.example.json      私有配置示例（lead 参考项、各环节 cli/model/effort、异构切换）
    references/              契约模板、通用信封与代码专用信封、评审和汇报
    scripts/dispatch.sh      派发侦察、施工、方案评审、代码审查和独立评估，并自动记账
    scripts/dispatch_helper.py  Git 写入冲突检查、模型路由和无头输出提取
    scripts/ledger.py        核心运行台账：auto / note / scored / list（stats / efficiency 委托 analytics.py）
    scripts/analytics.py     离线委派统计、三端 token 占比、并发度与派发时机分析
    scripts/timing.py        兼容转发入口（委托 analytics.py）
    tests/                   单元测试
  agent-retro/
    SKILL.md                 四步流程（核验、分诊、追踪与确认、实施与归档）
    DESIGN.md                方法论和踩过的坑
    config.example.json      扫描配置示例（常用 CLI、流程领域表、技能目录和别名）
    references/tune.md       按需检查复盘流程
    scripts/scan.py          扫描三端会话与委派台账，产出指标、样本、turns.tsv
    scripts/skill_stats.py   技能清单、会话触发统计和三类客观信号
    scripts/turn.py          看一次介入或漏派会话之前那一回合的轨迹
    scripts/agy_log.py       兼容转发入口（委托 lib/rstack_shared/sessions.py）
    scripts/replay.py        实时工作区的定向回放与模型裁判
    scripts/rstack_paths.py  兼容转发入口（委托 lib/rstack_shared/paths.py）
    replays/README.md        回放格式与流程
    replays/examples/        回放题格式示例
    ledger/                  改动台账、调整记录模板
    tests/                   使用合成会话数据的单元测试
  agent-memory/
    SKILL.md                 记忆查询、分级核验、纠错回流及维护
    DESIGN.md                增量提炼、存量复核、凭证过滤及事务发布
    scripts/                 会话读取、提炼、归并、存量复核（review.py）和 rstack-memory CLI
    prompts/                 提炼、归并、复核协议及 types.md 中共享的类型规则
    systemd/                 每日 service 和 timer
    tests/                   单元测试
    config.example.json      私有配置示例
hooks/
  README.md                  hook 安装与用法
  pretool_guard.py           PreToolUse 守卫（读私有规则，没有就用内置 force-push-main 规则，带自测）
  guard_rules.example.json   守卫规则格式示例
  posttool_delegate_nudge.py 每段连续只读达到阈值时提醒一次（三端只读口径共用）
  install_hooks.py           为 Antigravity 和 Claude Code 合并 hook，并向 Codex 已有的 hooks.json 合并守卫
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
