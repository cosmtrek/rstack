# Replay Cases

English | [中文](../../../docs/zh/skills/agent-retro/replays/README.md)

Keep personal cases in `$AGENT_RETRO_DIR/replays/*.json`, defaulting to `~/.rstack/agent-retro/replays/` (`$RSTACK_HOME/agent-retro/replays/`), outside the repository. Copy the templates in `examples/` and adapt their working directories and prompts. For a first run, use `scripts/replay.py --example --out <directory outside the repository>` to verify Codex replay with synthetic files.

Required fields are `id` (unique case ID) and `prompt`. Optional fields are `cwd` (defaults to the home directory), `origin`, `expected` (reference conclusion for the judge), `must_contain` and `must_not_contain` (lists of regexes), `note`, and `paused` (reason to skip).

Replay and judging use read-only Codex sessions with additional approvals, MCP, and web search disabled. Prompts, source material, full answers, and reference conclusions can enter model context. Sanitize them before writing cases. Pass, fail, and unjudged are `true`, `false`, and `null` respectively. The results go in the output directory at `replays/summary.json`.
