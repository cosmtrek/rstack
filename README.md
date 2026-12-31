# rstack

English | [中文](docs/zh/README.md)

A local orchestration, shared-memory, and retrospective toolkit for coding agents (Antigravity, Codex, Claude Code).

## Why rstack

Built from daily multi-agent use around two engineering ideas:

- **Cross-model division of labor and oversight.** Different model families have different strengths and blind spots. Splitting planning, sandboxed execution, and independent review across model families—and logging every round by model—lets each model play to its strengths while making regressions or model degradation show up in the ledger fast.
- **Keep workflow state out of the context window.** Writing a skill should look like software engineering, not stuffing everything into a fragile prompt. Complex workflows belong in explicit state machines and durable local state (Git transactions, JSONL ledgers, watermarks, retry queues, and gates), leaving the LLM to focus on judgment.

## Problems it solves

- **Context bloat, blind spots, and invisible regressions.** Reading files and debugging in the main session drives up cache-read costs, which accounted for about 80% in sampled runs; a model reviewing its own plan misses its own blind spots; without per-model records, quality drops are pure guesswork.
- **Cross-agent amnesia.** Decisions, preferences, and environment details confirmed in one harness disappear when you switch agents or start a new session.
- **Recurring mistakes.** Corrections made in chat vanish next week, and piling more static rules into prompts adds noise without proving the fix works.

## Approach

`rstack` closes the loop with three stateful skills and companion hooks—built on Bash, Python's standard library, and Git. Workflow state and memory are stored locally, with no vector database or separately hosted service required.

Delegation, memory processing, and replays send relevant task context or session content to model providers through your locally configured model CLIs and consume provider tokens. Memory previews with `--dry-run` can also make model calls.

<p align="center"><img src="docs/overview.svg" alt="rstack overview showing per-task delegation and logging, nightly shared memory, and weekly retrospectives that update the shared environment" width="100%"></p>

| Skill | Role in the loop | State kept outside context |
|---|---|---|
| [`agent-lead`](skills/agent-lead/SKILL.md) | Contract-based delegation, design and code review, and cross-family independent evaluation | Atomic run dirs, workspace snapshots, `records.jsonl` ledger by Lead & executor model |
| [`agent-memory`](skills/agent-memory/SKILL.md) | Nightly distillation of confirmed facts/decisions + gated drift review | Private Git repo, `.state/` watermarks, pending session work, tombstones, review state |
| [`agent-retro`](skills/agent-retro/SKILL.md) | Weekly session & ledger retrospective turning human interventions into dynamic patches | `metrics.jsonl`, `turns.tsv`, change ledger, targeted read-only model replays |

Together they form a feedback loop: `agent-lead` logs every delegation and review outcome; `agent-memory` distills confirmed facts nightly and checks existing entries for drift; `agent-retro` scans sessions across all three harnesses plus the delegation ledger weekly, turns recurring failures into hooks, scripts, skills, rules, or memory, and verifies fixes with deterministic tests or targeted model replays.

### agent-lead — Delegation by brief and cross-model review

<p align="center"><img src="docs/agent-lead.svg" alt="agent-lead workflow showing a lead session, recon, implementation, requirement verification, whole-diff blind review, cross-model design review, and ledger tracking" width="100%"></p>

- **Any main session can lead.** Antigravity (agy), Codex, or Claude Code can run the workflow. Private `agent-lead.json` sets model references and routing per stage.
- **Delegate to reduce cache reads.** Cache reads get more expensive as context and turn count grow. Offload file reading and debugging.
- **The Lead owns decisions.** Recon precedes decisions, then implementation and Lead requirement verification. Risky changes get a brief-free whole-diff review after verification, using `REVIEW_BASE=<ref>`. Complex designs get cross-model review before approval. For a blind second opinion, send raw inputs via independent evaluation (`STAGE=评估`). The Lead adjudicates findings. See the [setup guide](docs/setup.md#supported-harnesses) for routing.
- **Brief gaps drive most rework.** Use seven sections with fixed meanings. Record unverified rules as assumptions to check. Each round goes in the ledger for comparisons by Lead and executor model.

See [DESIGN.md](skills/agent-lead/DESIGN.md) for design trade-offs.

### agent-memory — Shared memory across agents

<p align="center"><img src="docs/agent-memory.svg" alt="Nightly collection, distillation, consolidation and publishing into private Git memory, with gated drift review, shared lookup and correction, and four entry types" width="100%"></p>

- **Distill incrementally every night.** Scan Antigravity (agy), Codex, and Claude Code main sessions. Skip evaluations, simulations, and directories marked `.no-memory`. Filter credentials and store confirmed facts, preferences, and decisions in `$RSTACK_HOME/memory`. Publish validated consolidation operations.
- **Review existing entries after the daily increment.** A zero-token gate checks active correction reports, exact mentions of changed repository paths (including renames and deletions), and newly expired absolute dates. Manual review also rotates older entries. Review uses allowlisted evidence and writes a separate maintenance batch with the report and `.state/review-state.json`. Entry bodies and `confirmed` stay intact.
- **Use memory at the lowest priority.** Global rules come first, followed by repository state, native agent memory, and shared memory.
- **Look up and correct on demand.** `rstack-memory find <words>` scores multiple words, supports `--here`/`--topic`/`--global` and historical aliases, and shows confirmation dates and the `[待核实]` marker (awaiting verification). Lookup reads a fixed Git commit. Use `note` to leave a note and `report` to submit evidence without taking the publish lock.
- **Preview or roll back.** Use `run --dry-run` or `review --dry-run` to preview and `status` to inspect reconciliation without writing. `revert` records fact withdrawals and can undo maintenance batches while preserving original sources. `rescan` rereads sessions.

See [DESIGN.md](skills/agent-memory/DESIGN.md) for the design and [docs/setup.md](docs/setup.md#agent-memory) for permissions and timers.

### agent-retro — Turn recurring failures into fixes

<p align="center"><img src="docs/agent-retro.svg" alt="Four-step retrospective that verifies prior changes, triages sessions and the delegation ledger, traces turning points, and verifies approved fixes by tier" width="100%"></p>

- **Trace failures to the environment.** Identify what signal was missing, what noise got in the way, or which tool misled the agent at the turning point.
- **Read short user messages.** Classify corrections and progress checks manually. Regex tags are triage hints, and v14 removes intervention and self-correction rates from the formal metrics.
- **Measure delegation outcomes and efficiency.** Track first-pass rate, brief gaps by Lead model, the share of tokens offloaded across the three harnesses, and sessions that read extensively without delegating.
- **Inspect traces before fixing recurring issues.** Prefer hooks and scripts where they can enforce the fix. Use deterministic tests for scripts, hooks, and ledger behavior, and targeted read-only replays for high-risk prompt or behavioral rules.
- **Audit skill usage.** Count triggers by session across personal, project, and plugin skills and distinguish explicit from automatic invocation. Inspect 28-day idle skills and plugins, long descriptions with low use, and high explicit invocation ratios.
- **Follow up next period.** Verify archived changes against their recorded evidence. Use the [on-demand checklist](skills/agent-retro/references/tune.md) when the retrospective itself has a concrete problem.

See [DESIGN.md](skills/agent-retro/DESIGN.md) for the method and lessons learned.

## Supported Harnesses

| Skill or component | Antigravity (agy) | Codex | Claude Code |
|---|---|---|---|
| `agent-lead` | Lead and read-only recon, design review, code review, and independent evaluation | Lead and all execution stages | Lead and maintenance-mode backend for stateless read-only stages |
| `agent-retro` | Yes | Yes | Yes |
| `agent-memory` / `rstack-memory` | Yes | Yes | Yes |
| Session scanning and token metrics | Excludes subagents when nesting metadata is available and filters headless dispatch | Separates interactive sessions and headless dispatch | Yes |
| Hooks (guard and nudge) | `run_command` guard, `PostToolUse` counting, and `PreInvocation` nudges | Live `PreToolUse` command guard via `hooks.json`, with shared read-only counting for retrospectives | Yes |

See [docs/setup.md](docs/setup.md#supported-harnesses) for session sources, directories, and permissions.

## Language Support

English and Chinese documentation is available. Skill instructions are maintained in English. Some CLI arguments, ledger enums, internal markers, and diagnostics use Chinese literals. Preserve documented protocol values verbatim.

Read all short user messages in `turns.tsv`. Built-in patterns mostly match Chinese and only provide optional hints for manual triage. Use [the example config](skills/agent-retro/config.example.json) to add patterns for the languages you review.

## Installation

Use your usual harness as the main session. rstack supports Antigravity (`agy`), [Codex](https://github.com/openai/codex), and [Claude Code](https://docs.claude.com/en/docs/claude-code). Sign in to the Codex CLI for the default execution backend. Install Python 3.11+, Bash, Git, and GNU `timeout` (on macOS, `brew install coreutils`).

By default, the installer links the skills and `~/.local/bin/rstack-memory`, initializes `$RSTACK_HOME`, and installs the repository's public-content pre-commit check. It adds the memory inbox to Codex's `writable_roots` in `config.toml`. If it finds the Antigravity CLI configuration directory, it also grants permission in `settings.json` to run `rstack-memory note`, `find`, and `report` and read the memory directory. The installer backs up existing settings before changing them. Set `CODEX_SKILL_DIR` or `AGY_SKILL_DIR` to an empty string to skip that harness's skill links and memory permission changes. The separate `--hooks` option updates Antigravity and Claude Code hook settings and adds the guard to Codex's existing `hooks.json`.

```bash
bash install.sh
bash install.sh --hooks                  # Optional: merge hooks for agy, Codex, and Claude Code after backup
bash install.sh --hooks --memory-timer   # Optional: also install the daily memory timer, then enable it manually
```

Merge the rules you need from [global/AGENTS.example.md](global/AGENTS.example.md) into your global instructions. To customize delegation, copy `skills/agent-lead/config.example.json` to `$RSTACK_HOME/config/agent-lead.json`. Start a fresh session.

See [docs/setup.md](docs/setup.md) for installer behavior, environment variables, and private configuration.

## Getting Started

1. Invoke `/agent-lead` in an Antigravity (agy), Codex, or Claude Code main session. Delegate a read-only task, verify the result, and record it with `ledger.py note`.
2. Invoke `/agent-retro` for the last seven days. Check scan coverage and `lead` delegation metrics, then use `turns.tsv` and missed-delegation samples to pick failures to fix.
3. Run the synthetic replay to confirm that it can launch Codex.

   ```bash
   python3 -I skills/agent-retro/scripts/replay.py --example --out "$(mktemp -d)"
   ```

4. Run a retrospective weekly and verify approved fixes by tier. Keep high-risk behavioral cases under `$AGENT_RETRO_DIR/replays/` and rerun selected cases with `--only`.

## Documentation

- [docs/setup.md](docs/setup.md) covers installation, configuration, harness support, public and private data, and upgrades.
- [docs/layout.md](docs/layout.md) describes the repository layout.
- Each skill's `SKILL.md` explains how it works and its `DESIGN.md` explains the rationale.
- [AGENTS.md](AGENTS.md) covers bilingual maintenance and the required checks.

Adapt the rules using your own ledger. Keep environment-specific changes in `$RSTACK_HOME`.

## License

[MIT](LICENSE)
