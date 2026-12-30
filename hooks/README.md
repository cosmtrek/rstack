# Antigravity, Codex, and Claude Code Hooks

English | [中文](../docs/zh/hooks/README.md)

- [`pretool_guard.py`](pretool_guard.py) is the PreToolUse command guard for Antigravity `run_command`, Codex `Bash`, and Claude Code `Bash`. It blocks known high-cost mistakes or asks for confirmation and explains how to fix them.
- [`posttool_delegate_nudge.py`](posttool_delegate_nudge.py) injects a delegation reminder without blocking. Antigravity counts in `PostToolUse` and injects a `systemMessage` in `PreInvocation`. Claude Code uses `PostToolUse`.
- [`install_hooks.py`](install_hooks.py) idempotently merges hooks into Antigravity's `hooks.json`, Claude Code's `~/.claude/settings.json`, and (when present) Codex's `${CODEX_HOME:-~/.codex}/hooks.json` (`--agy`, `--claude`, or `--codex`). Codex receives the `PreToolUse` command guard only. It preserves existing hooks and backs up settings before editing.
- [`guard_rules.example.json`](guard_rules.example.json) shows the rule format.

`$RSTACK_HOME` defaults to `~/.rstack`. Keep rules and logs there, outside the repository.

Antigravity (agy) and Claude Code run both hooks live. Codex runs `pretool_guard.py` live via `hooks.json` (when present) and relies on global rules, preflight scripts, and post-hoc `timing.py` / `agent-retro` checks for missed delegations. Prefer scripts where feasible.

## Writing Guard Rules

- **Store rules privately.** Set `$RSTACK_RULES` to a JSON file or copy `guard_rules.example.json` to `$RSTACK_HOME/config/guard_rules.json` and edit it there. If the file is missing or unreadable, `pretool_guard.py` uses its built-in examples. A readable private file replaces those examples. Rules with invalid regexes are skipped individually. Keep rules from your own retrospectives private and change the repository only for improvements to the matching mechanism.
- **Default to `ask`.** Use `deny` when the operation will fail. Explain the correct action and the override in the message.
- **User confirmation.** A command ending with `# confirmed-by-user` is allowed and logged. Agents may add it only after explicit user approval.
- **Match narrowly.** Rules match command positions, such as line starts and positions after shell operators, with optional `timeout` or `env` prefixes. The guard isolates heredoc bodies, quoted or escaped shell syntax, and comments, and joins shell line continuations. It still checks recognized CPU-count substitutions in double quotes.
- **Help exemption.** Rules default to `exempt_help: true`. Only `-h` or `--help` before the argument terminator `--` in the matched command can exempt it. Use `"exempt_help": false` to guard help invocations too.
- **Allow on error.** The script exits 0 on exceptions. Settings specify a five-second timeout.
- **Replay before activation.** After adding or changing a rule, replay the previous week's Bash commands from transcripts and check that only intended commands match.
- **Install at user level.** Leave repository and plugin hooks in place. Other hooks retain the right to deny.
- **Log matches.** Each match writes rule, decision, session, and selftest to `$RSTACK_HOME/state/hooks/hits.jsonl`. Command text and working directories are excluded. agent-retro tracks matches, overrides as a proxy for false positives, and runs of zero hits. Fix excessive false positives and remove rules with persistently zero matches.
- **Self-test each rule.** Include a `selftest` command that short-circuits with `false &&` and carries `# retro-selftest`. Run `python3 -I pretool_guard.py --selftests` to list active self-tests. agent-retro runs them individually with the Bash tool each cycle and expects a block and a log entry. Scans record them as `<rule>:selftest` and exclude them from real matches.
- **Record the source.** Note which retrospective and problem produced each rule so its value can be reevaluated. Store provenance for private rules in `$RSTACK_HOME/agent-retro/ledger/changes.md`. The table lists the built-in examples.

| ID | Decision | Matches | Source |
|---|---|---|---|
| force-push-main | ask | `git push --force` to main or master | Example |
| prod-config-cli | deny | Production config changes via CLI, which approval controls reject | Example |

## Delegation Nudge

The default nudge threshold is 25 consecutive read-only calls (`NUDGE_THRESHOLD`). At twice that threshold (50 by default) and each subsequent interval, the stronger nudge asks the Lead to pause further investigation and delegate. It makes an exception for the last two or three steps and for non-delegable work such as multimodal-only or web-only research.

A real shell invocation of `dispatch.sh`, a native delegation tool call (such as `delegate_task`), or a recognized write resets the count. Reading the dispatch script or mentioning it in quoted prose or a comment does not reset it. The hook skips subagents and sessions with `RSTACK_DISPATCHED=1`.

- **Why it exists.** A model that loads only a specialized skill may miss the delegation rules. The hook gives it a reminder after a long read sequence.
- **Tuning the threshold.** The `kind()` function in `posttool_delegate_nudge.py` classifies read-only calls and dispatch resets across Antigravity (agy), Codex, and Claude Code. [`timing.py`](../skills/agent-lead/scripts/timing.py) and [`scan.py`](../skills/agent-retro/scripts/scan.py) reuse it to replay hypothetical nudge thresholds against historical main sessions and measure coverage, subsequent delegation, and outcomes.
- **State and self-test.** The counter is in `$RSTACK_HOME/state/hooks/nudge/<session>`, configurable via `NUDGE_STATE`. To test, use `--selftest` and `NUDGE_STATE=<temporary directory>`, feed N Read calls, and check that the Nth call emits a nudge.
