---
name: agent-retro
description: Review agent sessions weekly by default and turn recurring mistakes and missing context into hooks, preflight scripts, tools, skills, memory, and shared instructions. Scan Claude Code, Codex, and Antigravity across local projects, branches and worktrees, trace failure turning points, prefer dynamic fixes, verify with replays, and apply and log fixes after approval. Evaluate this process every two periods. Use /agent-retro (formerly /weekly-retro).
argument-hint: "[start time (defaults to the previous period's end)]"
---

# agent-retro Weekly Retrospective

`$WR` is the skill's installed directory, normally `~/.claude/skills/agent-retro/`, `~/.codex/skills/agent-retro/`, or agy's `~/.gemini/config/skills/agent-retro/`. `$RSTACK_HOME` defaults to `~/.rstack`. Use the same `$AGENT_RETRO_DIR` for all scripts, defaulting to `$RSTACK_HOME/agent-retro`. Each ISO week has a `<year>-W<week>/` subdirectory. Keep cumulative `metrics.jsonl`, personal `replays/`, and `ledger/` under the retrospective directory. The repository provides templates.

Scan configuration lives in `$RSTACK_HOME/config/agent-retro.json` (override with `AGENT_RETRO_CONFIG`). Guard rules live in `$RSTACK_HOME/config/guard_rules.json` and hook logs in `$RSTACK_HOME/state/hooks/`. See `DESIGN.md` for rationale.

## Principles

- Treat model capability as a constant. Explain what signal was missing, what noise crowded it out, what tool misled the agent, or where earlier feedback could have helped.
- A user correction or progress request indicates an environment gap. Capture it in a durable artifact. User decisions, new requirements, and scope changes are ordinary collaboration.
- Produce fixes that outlast one session. Read the full trajectory around the turning point before changing rules or instructions.

## 1. Update Last Period's Outcomes

On the first run, start seven days back and skip the follow-up. Later read the previous `retro.md` and `待验证` entries (the existing ledger's literal marker for pending verification) in `$AGENT_RETRO_DIR/ledger/changes.md`. Use changes in metrics, replay outcomes, recurrence, and hook hits and overrides to mark changes effective, ineffective, or still pending. Investigate ineffective changes as new findings. Leave unencountered scenarios pending.

- Compare normalized `metrics.json` `rates` per thousand tool calls or hundred user messages. For skill usage use session-based `skills.by_skill` (`skill_usage` is the old event count). For delegation see `lead` first-pass rates, `causes`, `gaps`, Lead models, `dispatch_input_share`, and `missed_heavy_count`. For `--help`, check the fraction of help sessions that loaded the cheat sheet and gaps in `help.top`.
- For recon fan-out compare v11 onward, using effective concurrency, parallel-time share, dispatch turns, and independently investigable samples. Keep verification pending when there were no splittable cases. Use implementation parallelism to establish a baseline and locate waits. A single request may be handled sequentially.
- Run `python3 -I "$WR/scripts/tune_due.py"` every period. On `DUE` complete sections 1 and 2 of `references/tune.md` and include them in step 6. On `NOT_DUE` skip them. These are script output literals. If the user asks only to evaluate or improve the retrospective, use the reference directly. Log completed evaluations with `## <date> (<year>-W<week> 评估)`. Keep the literal Chinese suffix " 评估" — scripts/tune_due.py matches it.

## 2. Collect Data

- Tell the user that the scan covers all local projects, including branches, worktrees, and temporary directories. Reports can include original messages, commands, paths, and resource IDs. Bring only excerpts needed for attribution into model context and redact credentials and unrelated identities first. Keep outputs private.
- For English sessions, copy the example `config.example.json` to `$RSTACK_HOME/config/agent-retro.json` and adapt the English `user_corr`, `user_obs`, and `empty_ok` patterns to avoid undercounting interventions. Assistant self-corrections still use a built-in Chinese pattern.
- If the current harness has live hooks installed, list the tests with `python3 -I <repository>/hooks/pretool_guard.py --selftests`. Run each test command separately through Claude Code's `Bash` or Antigravity's `run_command`. Each command should be blocked. Run the tests before setting `--until` and invoking `scan.py` so the hits fall inside the scan window. In Codex or another harness without live hooks, record the result as unverified or verify from a supported harness.
- Run `python3 -I "$WR/scripts/scan.py" --since <start> --until <end>`. Use the previous `until` from the last `metrics.jsonl` line as the next start and give an explicit end for reproducibility. The default output uses the endpoint's ISO week. `--out` may designate a directory outside rstack. Check `metrics.json` `coverage` for all repositories and worktrees used this week.
- Inspect `intervention_correction`, `intervention_observability`, `empty_confirm` (a bare approval to an unnecessary stop), `self_correction`, `help_lookup`, `denied`, and `tool_error` with `error_kinds`.
- `flows.top` reports workflow instance and session counts, average and maximum steps, elapsed time, help lookups, and dedicated tool adoption (`tool_share`). `repeated_entities` identifies manually repeated IDs or coordinates seen in at least three sessions, and `adhoc_wrappers` identifies temporary API wrappers. Unlisted commands group by program and subcommand. Add groups that rank highly in two consecutive periods to the configured `domains`, with a tool regex when applicable.
- `lead` aggregates first-pass and eventual success, hand fixes, `causes` (`brief`, `env`, `capability`, `right_stop`), `gaps` and `gap_details`. Compare `by_stage` and `by_lead`. `reopened` catches first dispatches from past periods reworked this period and qualifies earlier first-pass scores. Check `reviews` adoption and misses, `efficiency.env_failures` and slow rounds, three-harness `dispatch_input_share`, `unscored` rounds missing `ledger.py note`, and `timing.missed_heavy` sessions with at least 60 reads and zero dispatches.
- From v11, `efficiency.parallelism` uses rounds starting within the period and their full durations. Compare effective concurrency (total duration divided by total busy time), parallel-time share (at least two concurrent jobs), and peak. Overlap must exceed two seconds. Stage and Lead rows compare within groups and `all` spans groups. `timing.fanout` counts planning turns in a single main session with at least two dispatch calls divided by all turns with dispatch. Multiple dispatches in one shell tool call count once. Wall-clock overlap can come from different sessions. Lead attribution uses the dispatch-time model.
- `skills` inventories personal, plugin, synced, and repository skills under `.claude/skills` and `.agents/skills`. Compare sessions by harness, explicit or automatic trigger, and week. `corrected_after_auto` counts corrections on the first user message after automatic loading. Verify `co_used`, `similar_descriptions`, and candidates to disable, remove, rewrite, narrow, shorten, or merge by reading their descriptions, bodies, and relevant sessions. Put verified proposals in step 6. Resolve `unlisted` via `skill_dirs` and old names via `skill_aliases` in `agent-retro.json`.
- In `hook_hits`, check each rule's hits and overrides. Each installed rule's self-test should appear as `<rule>:selftest`. When tests ran through installed live hooks within the scan window, investigate any unblocked command or missing self-test hit before interpreting real hits. Suggest dropping rules after three periods with zero real hits and passing self-tests.
- Retrospective activity from the invocation or scan/replay onward is excluded and listed under `excluded_retro_sessions` as session and cutoff. Earlier development in that session still counts. agy sessions have an `ag:` prefix and child sessions with `nesting_depth > 0` are excluded in `excluded_agy_subagents`. If `sessions.agy` is zero despite use, check outside `${GEMINI_HOME:-~/.gemini}/*/brain` and add paths through `agy_brain_dirs` or `AGY_BRAIN_DIRS`.
- Read all short user messages in `turns.tsv`, including untagged ones. Record manually verified counts in `retro.md`. Add missing local phrases to `user_corr`, `user_obs`, or `empty_ok` in `agent-retro.json`. These are ORed with built-in patterns. Change built-ins only for generally applicable patterns. Use the UI or API of uncovered agents only if used for development this period.
- Check all memory directories once after resolving symlinks, looking for oversized indexes and files, completed work still indexed, broken references, duplicates, and contradictions.

## 3. Find Failure Points

Combine samples and sessions to identify interventions, self-corrections, repeated failing calls or switching back and forth, and tasks with excess steps. Group by root cause.

- Use `turn.py` to investigate missed dispatches in `timing.missed_heavy`. Look for descriptions that failed to trigger, specialized skills taking precedence, or Lead models that tend to work alone. Group `causes.brief` by the actual rules in `gap_details`. Look at persistent `efficiency.env_failures` for sandbox or credential gaps and `unscored` for missing ledger notes.
- Sample `long_solo_recon` for separable inquiries and compare turn-level fan-out. Check `serial_multi_exec` and `wide_solo_exec` for avoidable waits and check data dependencies, shared files, and validation resources. Implementation concurrency has no hard target.
- Inspect `flows.top` for at least five instances averaging at least four steps, and see whether the previous period agrees. Read the most expensive sample with `turn.py` and identify repeated steps, available tools or cheat sheets, and whether low `tool_share` reflects poor discoverability or inadequate tools. Classify the former as perception and the latter as action.

## 4. Attribute the Turning Point

Batch `python3 -I "$WR/scripts/turn.py" '<session>|<month-day time>|<keyword>' ...` to see the previous user message, tool calls, and final assistant text. The output is truncated. Delegate full-length traces if necessary under shared delegation instructions and request only the completed four questions.

1. Locate the first departure from the optimal path or the first repeated ineffective action.
2. Reconstruct what the agent could see at that moment. Identify missing information, noise, or misleading signals.
3. Record what happened versus what was expected, why the wrong choice seemed reasonable, which environment component should surface the signal automatically, and how a replay will show the same task converging without a reminder.

## 5. Choose a Fix

| Layer | Symptoms | Dynamic fix (preferred) | Static fallback |
|---|---|---|---|
| Perception | Rules or entry points hard to find, noisy output | Preflight facts, output filtering and truncation | Entry map, layered instructions, descriptions, memory |
| Action | Difficult tools or parameters, repetitive multi-step work | Wrap repeated operations in a script or tool and constrain arguments | Verified CLI examples |
| Feedback | Unnoticed mistakes, confusing errors, late failures | PreToolUse guard (repository `hooks/README.md`), actionable error messages, preflight | `feedback` or `reference` memory |

Prefer scripts for fixes that need to reach hosts such as Codex where the hook is unavailable. Replay a week's Bash commands before adding or editing hook rules. Trim, archive, merge, or delete stale memory as appropriate and move chronological notes out of memory. Suggest changes to user habits without applying them.

## 6. Obtain User Confirmation

For each proposal list the four-question summary, layer, dynamic or static fix, location, metrics, and replay cases. Present at most five patches ranked by estimated weekly savings (steps or interventions, stable across two periods) times likelihood of use. Include both factors. Hooks, always-present instructions, and descriptions are more discoverable than skill bodies. Keep other findings in `retro.md` observations and promote them if they recur.

Wait for item-by-item adoption, modification, or rejection before edits. Include due retrospective tuning and skill inventory proposals in separate groups. Inventory has a separate cap of five, requires confirmation, and is advisory for repository skills and plugins. Changes allowed before approval are reporting and metric updates, ledger follow-up, scan-definition corrections, and factual memory corrections or omissions. Wait for confirmation on hooks, shared instructions, skill behavior, and memory deletion or archiving. Log user changes already made for next-period verification without proposing them again.

## 7. Apply, Write Replay Cases, and Verify

- Scope changes to the personal environment: hooks, scripts, skills, shared instructions, memory, and reports. Give advice only for business code and team `AGENTS.md` or `.agents/` files.
- Keep private patterns, guards, local dispatch constraints, examples, IDs, and paths under `$RSTACK_HOME`. Public changes carry reusable mechanisms and fixes. Run `bash scripts/check_public.sh` before committing public changes and move private content to private storage or generalize it. Edit the source file shared via symlinks for global instructions. Before deleting memory, check for inbound `[[...]]` links.
- Write at least one read-only replay per adopted finding in `$AGENT_RETRO_DIR/replays/` using `replays/examples/`. Set a clear `prompt`, a one-sentence `expected`, and an origin. Pin a commit or snapshot. Rewrite production writes into requests for steps only. Remove credentials and unrelated private details before sending prompts and expected answers to models.
- Run `python3 -I "$WR/scripts/replay.py" --out <period-directory> --only <case-ids>`. A new read-only Codex session answers and a separate read-only Codex session instructed not to use tools judges. Manually inspect answers. Execution or judging errors are unjudged. Diagnose and retry those. Return to triage when the fix fails the replay.
- Replay cases associated with this period's changes and previous failures. Set `paused` with a reason for repeatable environment failures and remove it once fixed.

## 8. Record and Report

- Write `retro.md` with findings, four-question summaries, Lead first-pass rates, contract gaps, token offloading and missed dispatches, changes by type, replay outcomes, user decisions and rejection reasons, and memory index sizes before and after.
- Add `week` to `metrics.json` and append it to `metrics.jsonl`. Compare affected flows' average steps and `tool_share` next period. Record `METRICS_VERSION` when scan definitions change.
- Record effective recon concurrency, turn-level fan-out, samples supporting acceptance, implementation concurrency baseline, verified bottlenecks, and dispatch and planning turn counts.
- Add one row per change to `$AGENT_RETRO_DIR/ledger/changes.md` with dynamic/static type, metric, replay ID, and `待验证` (pending verification, the literal used in existing ledgers). Include rejected changes.
- Summarize last period's outcomes, this period's findings, applied fixes, replay pass rate, items the user needs to handle, and any retrospective evaluation result.
