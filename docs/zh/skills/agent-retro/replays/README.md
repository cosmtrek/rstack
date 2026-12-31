# 回放题

[English](../../../../../skills/agent-retro/replays/README.md) | 中文

确定性的脚本、hook 和台账行为用单元测试验收。模型回放用于高风险提示词或行为规则。`replay.py` 检查用例 `cwd` 的实时文件，包括未提交改动和可用的已安装技能。做历史对比时，先准备对应的独立 checkout，再把用例 `cwd` 指向它。

个人用例放在 `$AGENT_RETRO_DIR/replays/*.json`，默认是 `$RSTACK_HOME/agent-retro/replays/`（私有根目录默认 `~/.rstack`）。按需调整 [examples/](../../../../../skills/agent-retro/replays/examples/) 中的模板。从技能目录运行 `python3 -I scripts/replay.py --example --out "$(mktemp -d)"`，用独立临时目录的合成数据验证 CLI 能否执行回放，避免覆盖本期目录的 `summary.json`。输出目录须位于仓库外。

每个用例必须有唯一的 `id`、题面 `prompt` 和至少一条有效断言。可以填写非空的 `expected` 作为裁判的参考结论，填写带有效模式的 `must_contain` 或 `must_not_contain` 正则列表，也可以组合使用。正则应能区分合规回答与回归。可选字段包括 `cwd`（默认家目录）、`origin`、`note` 和 `paused`（停跑原因）。

回放和裁判使用只读 Codex 会话，关闭额外审批、MCP 和网页搜索。题面、作答材料、完整回答和参考结论都可能进入模型上下文，使用前先脱敏。通过、失败和未判定分别记为 `true`、`false` 和 `null`，记录在 `replays/summary.json`。

运行 `python3 -I scripts/replay.py --out <本期目录> --only R001,R002` 可重跑选中的用例。摘要按 ID 更新这些用例并保留其他条目。显示的总数和退出状态仅统计本次执行的用例。全量运行会替换摘要。
