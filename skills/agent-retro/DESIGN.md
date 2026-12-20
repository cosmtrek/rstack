# agent-retro Design Notes

English | [中文](../../docs/zh/skills/agent-retro/DESIGN.md)

`SKILL.md` describes the procedure. These notes explain choices drawn from the change ledger (`ledger/changes.md`) and evaluations (`ledger/tune-log.md`), with personal and business details removed.

## 1. Turn Recurring Errors into Durable Environment Changes

A correction made in one session can disappear at the next. Put the signal where the next session will see it at the decision point:

```
Interventions, repeated ineffective work, costly workflows
  -> scan.py prelabels and a person verifies
  -> first turn that departs from the best path
  -> turn.py and four questions
  -> perception, action, or feedback
  -> prefer hooks, preflight scripts, or tools over static guidance
  -> user confirms each change, then apply it and add a read-only replay
  -> replay.py checks a fresh headless session without hints
  -> mark 待验证 (pending verification) and assess next period with metrics and replays
```

Treat model capability as given and identify the missing signal, noise, or misleading output. Count corrections and progress requests as interventions, while approvals and changes in requirements or scope remain normal. Prefer fixes useful after the original session, and inspect what the agent actually saw at the turning point.

## 2. Prefer Dynamic Fixes

Documentation and memory require the agent to find them at the right time. A hook runs at the command, a preflight script exposes facts directly, and a wrapper prevents repeatedly assembling the same sequence. Rank likely adoption by command-time hooks or always-present instructions and skill descriptions, followed by skill bodies, then memory. When static patches dominate for several periods, check whether the analysis reached the root cause.

## 3. Metric Definitions

Each lesson below led to a rule in `scan.py`. Increment `METRICS_VERSION` whenever its definitions change.

- Filter by record timestamps. Session file modification times include older portions of long sessions.
- Cut retrospective sessions off at invocation, keeping earlier development. Previously quoted examples dominated some self-correction counts.
- Use regexes for preliminary tagging. One sample had one automatic correction tag and ten human-identified corrections. Read `turns.tsv` and supplement patterns.
- Count explicit rejection text only. Generic “denied” or “not allowed” in tool output produced many false positives.
- Sample sessions round-robin to prevent one from filling the sample.
- Limit help detection to configured CLIs (`help_clis`) so commands such as `git grep -h` are excluded.
- Skip long user messages when counting interventions. Messages above 300 characters are often task briefs for child sessions.
- Compare `rates` per thousand tool calls or hundred user messages. Session volumes vary substantially across periods.
- Start analysis from the last `until` to avoid gaps.
- Agy child sessions have their own brain records with delegated briefs as apparent user messages. Exclude `nesting_depth > 0` via `conversation_summaries.db` and strip host wrappers like `<USER_REQUEST>`.
- Remove headless dispatches, automated bots, and cross-thread child sessions when measuring token offload and missed dispatches (at least 60 reads, zero dispatches). Filter using session IDs from `runs/*/meta`, `source=exec` or `sdk-cli`, bot workspaces, and non-user message prefixes.

## 4. Include Costly Successful Workflows

A common chat retrieval, investigation, and reply workflow took 4–17 steps without errors. Command-level failure counts missed it, especially across multiple CLIs, intervening user messages, and variable-based commands like `"$S" send`.

`flows` divides sessions by user messages and classifies each command by domain. Merge adjacent segments in the same domain within three segments and under 60 minutes. Rank by instances times average steps and report elapsed time, help lookups, `tool_share`, and repeated IDs across sessions. The heuristic measures command groups by tool, omits reads, misses workflows spanning domains, and approximates cost using steps and elapsed time.

With multiple host and Lead models, differences in `cause=brief`, token offloading, and missed delegation opportunities became useful weekly signals. Version 9 added delegation outcomes, execution friction, and missed dispatches to the weekly scan.

## 5. Replay with Fresh, Unprompted Sessions

- Regexes can misread negation. Write a concise `expected` conclusion and judge with a tool-free model call. Use guard regexes such as `must_not_contain` for forbidden text and inspect the judge's answer manually.
- Pin a commit or snapshot so changing live state cannot invalidate the reference answer. Convert writes to “describe the steps” tasks and keep replay read-only.
- Use `paused` when headless credentials or other environment issues cause repeatable failures. Restore the case after repair.
- Use `stdin=DEVNULL` for background `codex exec`, which otherwise waits for non-terminal input.
- Replay removals too. Removing half a seemingly redundant sentence from shared instructions once failed replay, so the change was reverted.

## 6. Evaluate the Retrospective

Run `references/tune.md` every second period as determined by `tune_due.py`. Stable intervention rates suggest the fix missed the turning point. Persistent `待验证` (pending verification) suggests the outcome cannot be measured. Low adoption can indicate bad attribution or out-of-scope proposals. One period adopted only one of seven. A later cap of three suppressed high-frequency workflows, so the cap is now five ranked by expected savings times likely adoption.

Run per-rule `selftest` commands to distinguish broken hooks from absent scenarios. Suggest removal after passing self-tests and three periods of zero real hits. Remove persistently unused metrics, unread steps, and replays that always pass. Keep specific case details in the private ledger and the skill focused on criteria and boundaries.

## 7. Boundaries

- Restrict changes to personal hooks, scripts, skills, shared instructions, memory, and reports. Give advice for business code and team repository agent settings.
- Keep local rules, regexes, cases, and restrictions under `$RSTACK_HOME`. Publish reusable mechanisms and fixes only, and run `scripts/check_public.sh` before commit. Scripts refuse output inside the repository to keep private case material out.
- Logging, scan definition corrections, and factual memory corrections can proceed immediately. Behavioral changes go through the confirmation table first.
- Suggest changes in user habits without applying them. Prefer scripts for improvements needed on hosts where the hook is unavailable.
