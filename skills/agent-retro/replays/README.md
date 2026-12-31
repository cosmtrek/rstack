# Replay Cases

English | [中文](../../../docs/zh/skills/agent-retro/replays/README.md)

Use unit tests for deterministic scripts, hooks, and ledger behavior. Reserve model replays for high-risk prompt or behavioral rules. `replay.py` is a smoke check of the live files in the case's `cwd`, including uncommitted changes and available installed skills. For a historical comparison, prepare the desired checkout separately and set the case's `cwd` to it.

Keep personal cases in `$AGENT_RETRO_DIR/replays/*.json`, defaulting to `$RSTACK_HOME/agent-retro/replays/` under `~/.rstack`. Adapt the templates in `examples/`. Run `python3 -I scripts/replay.py --example --out "$(mktemp -d)"` from the skill directory for a synthetic CLI smoke check without overwriting a period directory's `summary.json`. Keep outputs outside the repository.

Each case requires a unique `id`, a `prompt`, and at least one effective assertion. Use a nonblank `expected` reference conclusion for the judge, nonempty regex lists in `must_contain` or `must_not_contain`, or a combination. A regex should check a property that can distinguish conforming answers from regressions. Optional fields include `cwd` (defaults to the home directory), `origin`, `note`, and `paused` (reason to skip).

Replay and judging use read-only Codex sessions with additional approvals, MCP, and web search disabled. Prompts, source material, full answers, and reference conclusions can enter model context. Sanitize cases before use. Pass, fail, and unjudged appear as `true`, `false`, and `null` in `replays/summary.json`.

Run `python3 -I scripts/replay.py --out <period-directory> --only R001,R002` to rerun selected cases. The summary updates those results by ID and preserves unrelated entries. The displayed totals and exit status cover the cases run in that invocation. A full run replaces the summary.
