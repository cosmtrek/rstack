---
name: agent-retro
description: Review agent sessions weekly by default, trace recurring mistakes and missing context, and turn them into approved fixes to hooks, scripts, skills, memory, or shared instructions. Scan Claude Code, Codex, and Antigravity, then verify changes with unit tests or targeted behavioral replays. Use /agent-retro (formerly /weekly-retro).
argument-hint: "[start time (defaults to the previous period's end)]"
---

# Agent Retrospective

Use `$WR` for the installed skill and `$AGENT_RETRO_DIR` for private reports, replays, ledgers, and cumulative `metrics.jsonl`. The latter defaults to `$RSTACK_HOME/agent-retro`, with `$RSTACK_HOME` defaulting to `~/.rstack`. Scan configuration lives in `$RSTACK_HOME/config/agent-retro.json` or the path set by `AGENT_RETRO_CONFIG`.

## 1. Verify Last Period's Changes

Read the previous `retro.md` and the `待验证` (pending verification) rows in `ledger/changes.md`. Check the evidence named in each row, including recurrence, tool rates, hook hits or overrides, and relevant replay outcomes. Record the outcome, bring ineffective changes back to triage, and leave unencountered scenarios pending. On the first run, start seven days back.

Compare series only where the measurement is compatible across `METRICS_VERSION` values. v14 retires regex intervention and self-correction KPIs and makes repeated entities and cheat sheet loads conditional on configuration. Use the retained tool rates per thousand calls and compare configured fields only under matching configurations. For a concrete problem with the retrospective itself, use [the on-demand checklist](references/tune.md).

## 2. Scan and Triage

- Tell the user that the scan covers local projects, including branches, worktrees, and temporary directories. Keep outputs private and redact credentials and unrelated identities before bringing excerpts into model context.
- When verifying installed hooks, run the guard self-tests through a supported live harness before setting `--until` so the self-test hits fall inside the scan window.
- Run `python3 -I "$WR/scripts/scan.py" --since <previous-until> --until <end>`. Use the previous `metrics.jsonl` entry's `until` and an explicit end. The default output is the endpoint's ISO week under `$AGENT_RETRO_DIR`. Check `coverage` against the repositories and worktrees used.
- Read every short user message in `turns.tsv`, including untagged rows. Use the tags as hints and record manually verified counts in `retro.md`. Separate interventions from decisions, new requirements, and scope changes.
- Review `flows.top` for repeated costly workflows and low tool adoption. Review `lead` for first-pass outcomes, contract gaps, reopened work, and missed delegation or parallelism. For `skills`, inspect the inventory and the idle, long-description, and high explicit-use candidates before proposing a change.
- Review `hook_hits`, overrides, and relevant error samples (checking for the expected guard self-test hits). Check memory indexes and linked files when triage points to stale, duplicate, or conflicting guidance.

## 3. Trace Turning Points and Confirm Patches

Use `python3 -I "$WR/scripts/turn.py" '<session>|<month-day time>|<keyword>' ...` with locators from `turns.tsv`. Read the surrounding trace if the excerpt leaves attribution unclear. Answer four questions for each finding.

1. Where did the agent first depart from the useful path or repeat an ineffective action?
2. What could the agent see then, and what signal was missing, crowded out, or misleading?
3. Which perception, action, or feedback change would surface the right signal at that point?
4. What evidence would show the same task converging without a reminder?

Present up to five fixes ranked by estimated weekly steps or interventions saved and likelihood of use. Give each fix a location, layer, and verification method. Prefer dynamic fixes such as preflight checks, tools, and guards when they can deliver the signal at the right point. Keep remaining findings in `retro.md`. Wait for item-by-item approval before changing behavior, hooks, shared instructions, or deleting or archiving memory.

## 4. Apply, Verify by Tier, and Archive

- Apply approved changes to the personal environment. Give advice for business code and team instructions. Keep local patterns, IDs, guards, and cases in private storage. Check inbound links before removing memory.
- Use unit tests and deterministic fixtures for scripts, hooks, and ledger behavior. Use a targeted read-only model replay for high-risk prompt or behavioral rules. Write a meaningful assertion and sanitize the case before sending it to a model. Ask for steps when the original task involved writes.
- Run `python3 -I "$WR/scripts/replay.py" --out <period-directory> --only <case-ids>` for those behavioral cases. Replay reads the live working tree in the case's `cwd`. Inspect answers and diagnose unjudged results before retrying. See [Replay Cases](replays/README.md).
- Record findings, approved or rejected fixes, user decisions, and verification evidence in `retro.md`. Add one row per change to `ledger/changes.md`, with its evidence, replay ID when used, and `待验证` for next-period follow-up. Add `week` to the scan metrics and append the record to `metrics.jsonl`. Log changes to `METRICS_VERSION` in `ledger/tune-log.md`.
