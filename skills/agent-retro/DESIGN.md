# agent-retro Design Notes

English | [中文](../../docs/zh/skills/agent-retro/DESIGN.md)

`SKILL.md` describes the procedure. These notes explain choices drawn from the change ledger (`ledger/changes.md`) and evaluations (`ledger/tune-log.md`), with personal and business details removed.

## 1. Turn Recurring Errors into Durable Environment Changes

A correction made in one session can disappear at the next. Put the signal where the next session will see it at the decision point:

```text
01 Verify the previous period’s changes and pending outcomes
02 Scan and triage short messages, workflows, delegation, and skills
03 Trace turning points, diagnose the missing signal, and confirm patches
04 Apply approved fixes, verify by tier, and archive for follow-up
```

Treat model capability as given and identify the missing signal, noise, or misleading output. During manual triage, classify corrections and progress requests as interventions and record approvals and scope or requirement changes as normal progress. Prefer fixes useful after the original session, and inspect what the agent actually saw at the turning point.

## 2. Prefer Dynamic Fixes

A preflight script exposes facts when they are needed, and a wrapper puts a repeated sequence behind one entry point. For failures caused by missing context, put the signal in the instructions, skill, or memory that the next session will use at the turning point.

## 3. Metric Definitions

Each lesson below led to a rule in `scan.py`. Increment `METRICS_VERSION` whenever its definitions change.

- Filter by record timestamps. Session file modification times include older portions of long sessions.
- Cut retrospective sessions off at invocation, keeping earlier development. Previously quoted examples dominated some self-correction counts.
- Use regexes for preliminary tagging. One sample had one automatic correction tag and ten human-identified corrections. Read `turns.tsv` and supplement patterns.
- Count explicit rejection text only. Generic “denied” or “not allowed” in tool output produced many false positives.
- Sample sessions round-robin to prevent one from filling the sample.
- Limit help detection to configured CLIs (`help_clis`) so commands such as `git grep -h` are excluded.
- Keep short user messages in the triage table. Messages above 300 characters are often task briefs for child sessions.
- Compare compatible `rates` per thousand tool calls. Session volumes vary substantially across periods.
- Start analysis from the last `until` to avoid gaps.
- Agy child sessions have their own brain records with delegated briefs as apparent user messages. Exclude `nesting_depth > 0` via `conversation_summaries.db` and strip host wrappers like `<USER_REQUEST>`.
- Exclude delegated and automated sessions using run metadata, host session metadata, and bot workspaces.

With v15, `rates` covers help lookups, explicit denials, and tool errors per thousand tool calls. Read all short user messages in `turns.tsv`, including untagged rows. Record manually verified counts in `retro.md` and use `samples.md` for excerpts and `metrics.json` for full metrics.

`skill_stats.py` tracks session usage and surfaces three objective sentinels: 28-day idle skills or plugins, long descriptions with low usage, and high explicit `/name` invocation ratios.

## 4. Include Costly Successful Workflows

A common chat retrieval, investigation, and reply workflow took 4–17 steps without errors. Command-level failure counts missed it, especially across multiple CLIs, intervening user messages, and variable-based commands like `"$S" send`.

`flows.top` ranks workflows. The scanner divides sessions by user messages and classifies each command by domain. Merge adjacent segments in the same domain within three segments and under 60 minutes. Rank by instances times average steps and report elapsed time, help lookups, and `tool_share`. `flows.adhoc_wrappers` counts wrapper scripts and sessions. The heuristic measures command groups by tool, omits reads, misses workflows spanning domains, and approximates cost using steps and elapsed time.

The `lead` summary covers first-pass and final outcomes, manual fixes, contract gaps, reopened tasks, reviews, and dispatch efficiency. Breakdowns by Lead and stage help identify where failures recur.

## 5. Replay with Fresh, Unprompted Sessions

Verify deterministic scripts and ledger behavior with unit tests and fixtures. CI includes `lib/tests` and `skills/agent-retro/tests`. Use targeted read-only replays for high-risk prompt or behavioral rules. For tasks originally involving writes, ask for the steps.

A replay uses the live case `cwd`, including uncommitted changes and available installed skills. Prepare a separate checkout and set `cwd` to it for a historical comparison. Every case needs an effective assertion. Use `expected` for a tool-free model judge, or `must_contain` and `must_not_contain` for concrete patterns. Regexes can misread negation, so inspect the answer in context.

Run `replay.py --out <period-directory> --only <case-ids>` to rerun selected cases. Results merge by ID and preserve unrelated entries. Totals and exit status cover the cases run. A full run replaces the summary. See the [replay guide](replays/README.md).

## 6. Evaluate the Retrospective

Use the [on-demand checklist](references/tune.md) when a concrete problem arises in the retrospective itself. Trace it to original turns, coverage, workflow or delegation records, and tool error samples. For items marked `待验证`, check whether the scenario recurred and whether the recorded evidence can answer the question. Compare manually reviewed intervention frequencies in equivalent windows and account for `METRICS_VERSION` and configuration.

## 7. Boundaries

- Restrict changes to personal scripts, skills, shared instructions, memory, and reports. Give advice for business code and team repository agent settings.
- Keep local rules, regexes, cases, and restrictions under `$RSTACK_HOME`. Publish reusable mechanisms and fixes only, and run `scripts/check_public.sh` before commit. Scripts refuse output inside the repository to keep private case material out.
- Logging, scan definition corrections, and factual memory corrections can proceed immediately. Behavioral changes go through the confirmation table first.
- Suggest changes in user habits without applying them.
