# Evaluate the Retrospective

Run sections 1 and 2 when agent-retro step 1 marks the retrospective due through `scripts/tune_due.py` (every second period) or whenever the user asks to evaluate or improve the retrospective skill. Apply section 3 only after user confirmation.

Inputs include each period's `retro.md` and `replays/summary.json`, the cumulative `metrics.jsonl`, and the `ledger/changes.md` and `ledger/tune-log.md` files under `$AGENT_RETRO_DIR`. Also use `$RSTACK_HOME/state/hooks/hits.jsonl` (default root `~/.rstack`).

- Keep environment-specific rules, patterns, and cases in private storage. This includes `config/agent-retro.json` with supplemental `user_corr`, `user_obs`, `empty_ok`, and `flow_skip` patterns, `config/guard_rules.json`, and the personal replay set and ledgers.
- Keep generally applicable mechanisms and bug fixes in the public repository's skill, this reference, `scripts/`, and hook matching code.

## 1. Evaluate Outcomes (Read-Only)

Support each conclusion with ledger, metric, or session evidence.

| Question | Evidence | Signs of a problem |
|---|---|---|
| Are interventions decreasing? | `intervention_correction` and `intervention_observability` normalized by session count | Flat or rising rates suggest the fixes missed the turning point |
| Do changes work? | Effective, ineffective, and persistently pending proportions in `changes.md` and replay pass rates | Many ineffective fixes, recurring issues, or persistent `待验证` (pending verification) suggest unmeasurable acceptance |
| Are fixes dynamic? | Ratio of hooks, scripts, and tools to docs, memory, and instructions | Several periods dominated by static fixes suggest shallow triage |
| Do hooks work? | Per-rule hits, overrides (approximate false block rate), zero-hit streaks, and self-tests | High false blocks warrant narrowing. Propose removing a rule after three periods with zero hits and passing self-tests |
| Does the user adopt fixes? | Rejected proposals and reasons | Frequent rejection suggests incorrect attribution or a mismatch with user needs |
| Is delegation effective? | `lead` first-pass rate, `causes.brief`, `dispatch_input_share`, and `missed_heavy_count` | Persistently low token share or many missed dispatches suggest a broken entry point. Stable brief-related rework suggests the template or preflight rules miss the issue |
| What was missed? | User improvements raised outside the review, recurring issues absent from findings | Missing scan rules, uncovered sources, or incomplete trajectory reading |
| What does it cost? | Session tokens, subagent count, replay count, and time | Rising cost with unchanged intervention rates |

Sample `samples.md` for false positives such as task instructions tagged as interventions, and for missed hits. Retire or run less often replays with a persistent 100% pass rate, and adjust judging that is too strict or loose. Mark cases with repeatable environment failures `paused` until the environment is fixed. Check for new agents or providers missing from the scan.

## 2. Propose Adjustments

Tie each adjustment to a concrete finding. Remove unused indicators, unread steps, zero-hit hooks, and replays that no longer distinguish outcomes when appropriate.

- Bump `METRICS_VERSION` when changing a metric definition. Record the comparison break in `$AGENT_RETRO_DIR/ledger/tune-log.md` and rerun the baseline when needed. Changes limited to supplemental regexes in `agent-retro.json` keep the version number but still need a log entry.
- Keep the skill brief and focused on decision criteria and boundaries.

Add a separate retrospective evaluation group to the confirmation table in agent-retro step 6. Ask the user to decide item by item. Record a one-line finding even if there are no proposed adjustments.

Append a heading like `## <date> (<year>-W<week> 评估)` to `$AGENT_RETRO_DIR/ledger/tune-log.md` even if the user rejects all adjustments. Keep the literal Chinese suffix " 评估" — scripts/tune_due.py matches it.

## 3. Apply After User Confirmation

- Run `scan.py` for the past week, use `replay.py` on one or two cases, and replay the week's Bash commands against any hook changes. Check that all runs complete and the outputs are plausible.
- Apply private changes in `$RSTACK_HOME`. Run `bash scripts/check_public.sh` before committing public changes to rstack.
- Update the evaluation entry with periods and evidence, changes made, and how you will measure their effect.
