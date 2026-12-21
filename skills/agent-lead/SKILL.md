---
name: agent-lead
description: Keep planning, decisions, adjudication, and verification in the Lead session. Dispatch read-heavy investigation, agreed implementation, and independent design or code review, with default ledger tracking. Trigger when a new task needs extensive reading, when a plan is ready to build or repeated reads are consuming the conversation, and at the start of a design discussion involving unfamiliar modules. Handle small fixes and external writes in the Lead. Also use for /agent-lead (formerly /claude-lead, with recon= exec= review= design=).
---

# agent-lead Contract-Based Delegation and Independent Review

Let the executor gather evidence and the Lead work out the decision with the user. Dispatch implementation once the plan is clear. The current thread is the Lead, whether it runs in Antigravity (agy), Codex, or Claude Code. No particular Lead model is required. Keep the default ledger enabled.

`$DG` is the loaded skill's `scripts/` directory, usually one of `~/.claude/skills/agent-lead/scripts/`, `~/.codex/skills/agent-lead/scripts/`, or `~/.gemini/config/skills/agent-lead/scripts/`. `$RSTACK_HOME` defaults to `~/.rstack`. Private settings are in `$RSTACK_HOME/config/agent-lead.json` (template `config.example.json`). Runs are in `$RSTACK_HOME/state/delegate/runs/`, the private ledger in `$RSTACK_HOME/state/delegate/records.jsonl`, and the personal retrospective in `$RSTACK_HOME/state/delegate/retro.md` (template `ledger/retro.md`). See `DESIGN.md` for the rationale. Use `references/brief-template.md` for briefs. Dispatch appends `references/envelope.md` and, if present, `$RSTACK_HOME/config/envelope.local.md`.

Use `$DG/dispatch.sh` and `$DG/ledger.py` for this workflow. Native host subagents or T3 `delegate_task` would omit the baseline, contract envelope, scope warnings, and ledger statistics.

## Recon, Decision, Implementation, Review, and Verification

1. **Recon.** Dispatch to gather evidence when understanding the current state requires extensive reading. Default to Codex, with agy or Claude available for single-turn read-only recon. Ask for evidence, trade-offs, and unverified assumptions. Split two or more independent aspects into 2–4 concurrent assignments in the same turn. Each should answer a complete question through to its root cause, evidence, and boundaries. Avoid splitting by individual file or function or breaking up a strongly serial causal chain. Give each brief a distinct aspect and explicit boundaries. Write all briefs first, then launch all background dispatch calls in the same turn with distinct topic-aspect labels.
2. **Decision.** Cross-check reports. Resume the corresponding Codex session on a single open aspect, or dispatch newly exposed independent aspects in parallel. Decide trade-offs with the user and write them as hard invariants. Obtain cross-family design review for complex or hard-to-reverse plans before deciding.
3. **Implementation.** Dispatch agreed changes and acceptance checks together to Codex. The executor edits, tests, and fixes until the checks pass or a contract stop condition applies. When a change spans two or more independent repositories or nonoverlapping pages, views, or submodules in the same repository, split it into 2–4 concurrent implementation dispatches in the same turn (using distinct `<topic>-<subdomain>` labels and explicit exclusive boundaries so one session does not saturate the timeout). Keep edits to shared core files or tightly ordered steps sequential, or isolate overlapping edits with `git worktree add --detach`. Across independent repositories, launch downstream consumer implementations that only read the upstream contract (interfaces, handlers, IDL, or schema) as soon as that contract lands and enters `REVIEW`, rather than waiting for all upstream review rounds to finish; sync any field or semantic tweaks afterward with an incremental `RESUME=`. The Lead handles only small edits, cases where design and core code must evolve together (delegate peripheral changes and tests), or rapidly changing state and decisive writes only the Lead can perform. Having already read half the code is insufficient reason to take over.
4. **Code review.** For risky changes with completed acceptance logs, dispatch an independent read-only review, defaulting to Astra. When multiple independent implementation tracks finish together, batch their `REVIEW=` calls in the same turn (scoping each supplement to that track's files when tracks shared one worktree, or running one combined review), adjudicate findings, and batch accepted repairs back via `RESUME=` in the same turn.

At the start of a design discussion, use recon for unknown modules, callers, data flows, or differences across platforms and branches. Reuse the combined findings in later discussions. Discuss independent decisions while the assignments run. For investigations longer than a few minutes, request root cause, direct evidence, and draft reply. Verify evidence, agree on the fix, and resume the executor with `STAGE=施工 RESUME=…`, which changes a recon deliverable to code. Skip recon on straightforward tasks and let the executor check local details.

The Lead owns user decisions, final review, and external writes such as pushes, releases, deployments, configuration, database changes, and messages. Keep changing authorization or settings and decisive writes with the Lead. If the user asks to delegate one, propose a split or handle it directly. For dispatches tell the user the phase, backend model, and estimated time in one line. Reassess delegation when the task first arrives, when the user approves implementation, and after repeated reads. Antigravity (agy) and Claude Code can receive a nudge from `hooks/posttool_delegate_nudge.py`. Check your own call count in other hosts.

## Contract

Write a short brief about the task. The script supplies the snapshot, fixed constraints, and reporting format. Executors follow the brief literally, so verify facts before making them binding.

- **Hard invariants** cover business rules, interface contracts, settled trade-offs, and acceptance commands. Mismatches require a stop. Include real smoke tests for external dependencies.
- **Behavioral scope** defines behavior and known starting points. Other entry points and wiring, generated files, cross-client changes, and matching validation are in scope by default. State only actual exclusions.
- **Open decisions** are trade-offs still unsettled. Resolve those you can before dispatch and instruct the executor to stop on the rest.
- **Assumptions to verify** are uncertain external behavior, data structures, and rules about environments, exceptions, or scope. Verify against comparable interfaces before editing.
- **Business risk** covers task-specific boundaries the executor's sandbox and automatic review cannot infer. State authorized external writes by object and scope.
- **Mechanical decisions** include file presence, numbering, and naming, resolved from the repository.
- **Known facts** include verified details and relevant IDs. For recon, give ranked hypotheses with reasons and let the executor revise them. Define stop conditions by the question's required depth. Finding the immediate error alone seldom explains what is missing.

## Execute

```bash
"$DG/dispatch.sh" <workdir> <brief.md> <结论|代码> <label>
RESUME=<task_id|run-directory> "$DG/dispatch.sh" - <incremental-brief.md>
TASK=<original-task_id> "$DG/dispatch.sh" <workdir> <brief.md> 代码 <label>
```

The script expects literal `结论` (findings) and `代码` (code), and `STAGE=侦察|施工|评审|评估` (recon, implementation, design review, independent evaluation). The `审查` (code review) stage is entered through `REVIEW=`. `RESUME=` continues the same Codex session. Use `TASK=` for rework requiring a different worktree or new execution session.

- Recon and implementation default to the latest Codex `sol` with medium effort. Stateful implementation and resumption currently require Codex. Code review defaults to the latest Codex `astra` with medium effort, with `CLI=agy` and `CLI=claude` available for stateless read-only reviews.
- Design review and independent evaluation default to agy `gemini-4-carbon-medium` when the Lead is not agy. For agy Leads, both switch to Codex `astra` at medium effort. Configure this via `alt_when_same_cli_as_lead`.
- Dispatch detects the current `lead_cli` and `lead_model` first and falls back to private `lead` settings. Override detection with `LEAD_CLI=` and `LEAD_MODEL=`. Use `CLI=`, `MODEL=`, and `EFFORT=` to override the execution backend. `MODEL=terra` selects the latest Codex model in the family. `MODEL=default` uses the backend default.
- Use any user-requested stage model for that stage throughout the task. The ledger records `model_src=override`. Treat each stage override separately and acknowledge when several stages change. Resumptions and review repairs use the original model.
- Rework found during verification, including gaps in the contract, stays under the original task with `RESUME=` or `TASK=`.
- Use background calls, launch parallel work in the same turn, and wait for completion notifications. Avoid manual polling or sleep loops. agy runs concurrent `run_command` calls with low `WaitMsBeforeAsync` (1000–3000) and a suitable `NotificationTimeoutSeconds` (such as 1800). Codex uses background command sessions. Claude Code Bash uses `run_in_background: true`. Run directories are created atomically and ledger writes are locked. Different labels prevent collisions in concurrent dispatch.
- Pass `ORIGIN=user` on explicit user requests. Dispatch in the current worktree by default and use `git worktree add --detach` to isolate overlapping edits. Work on nonoverlapping tasks while delegated work runs. Stop a dispatch before taking over its investigation.

## Design Review

```bash
STAGE=评审 "$DG/dispatch.sh" <workdir> <review-material.md> 结论 <label>
```

`STAGE=评审` is the literal design review stage. Dispatch before decisions on hard-to-reverse data models, protocols, public interfaces, migrations, cross-module or cross-platform designs, formal PRDs, and user requests for a second perspective. Skip simple designs with a single reasonable solution.

- Choose a different model family than the Lead. Override via `stages.design`, `CLI=`, or `MODEL=`. agy uses automatic review with explicit read-only constraints and workspace comparison afterward. Codex uses a read-only sandbox. Claude disables write tools and refuses permission prompts.
- Include the goal and background, the proposal, settled constraints and decisions marked as out of scope, and separate lists of verified facts and assumptions. Omit your reasoning about why you selected the design. Inline relevant material from outside the workspace or give agy and Claude access through `ADD_DIRS` (their `--add-dir` permits reads). Codex already reads outside the workspace and uses that option for writes.
- Start a fresh stateless review after major revisions. Limit review to two rounds on one proposal.
- Show the user accepted findings with their changes, rejected findings with one-line reasons, and questions they must decide. Stop for a user decision or when rejecting a blocking or important finding. Otherwise proceed, subject to the user overruling a rejection.
- Record `--accepted N --rejected N` after deciding and use `note --missed` to record issues the review should have caught that later emerge.

## Code Review

```bash
REVIEW=<task_id> "$DG/dispatch.sh" - [supplement.md]
```

Dispatch after implementation, completed acceptance logs, and the Lead's first pass. Review cross-module or cross-platform edits, hard-to-reverse changes, external systems, and complex state. Small prose and mechanical edits can go directly to verification. If verification was interrupted, resume implementation first.

Start a fresh read-only session with the full brief including increments, the baseline, and the artifact directory. Include only accepted contract gaps in the supplement. Keep your reasoning and previous review findings out. Review is static.

Adjudicate each finding. Read the relevant code to resolve ambiguity. Reject unsupported-path findings and low-impact edge cases whose repair complexity outweighs the user impact. Record rejection reasons. Separate accepting a finding from choosing its fix. Write accepted findings as behavioral constraints. Prefer deleting redundant paths, reusing existing boundaries, or tightening input scope. Avoid new state, locks, retry cursors, or compatibility branches for minor edge cases.

Score the previous implementation round before sending the incremental brief through `RESUME=<task_id>`. Use `cause=brief` and `--gap` only when an accepted finding exposes an omitted or mistaken contract rule. Handle 1–3 line cleanup personally without `--hand-fixed`. Check that accepted fixes landed. Use a second clean `REVIEW=` round for significant repairs or original blockers. If blockers survive two reviews, take over or return to recon. For a paired comparison, review the same diff with two models across 5–8 risky tasks without implementation between reviews.

## Independent Evaluation (Second Opinion)

```bash
STAGE=评估 "$DG/dispatch.sh" <workdir> <brief.md> 结论 <label>
```

`STAGE=评估` is the literal independent evaluation stage. Use it when judgment-heavy work such as architecture options, PRD feasibility, or research conclusions needs a blind second opinion rather than a critique of an existing draft.

- **Keep it independent.** Supply only the raw inputs (original request, repository, and verified facts) and withhold the Lead's conclusions or recon report so the evaluator builds its own model and labels each claim as observed, inferred, or speculative. Reading the Lead's draft first turns evaluation into review and introduces anchoring bias.
- **Triangulate and adjudicate.** Run the evaluation in parallel with the Lead's analysis. Compare results afterward: agreement raises confidence, conflicts are settled against the code, and unique findings from the evaluator are spot-checked before merging into one combined conclusion for the user.
- **Routing and ledger.** Uses the same cross-family routing as design review (`stages.eval`, `EVAL_MODEL`, `CLI=`, or `MODEL=`). Stateless and non-resumable; send revised material with `TASK=<task_id> STAGE=评估`. Score with `ledger.py note … --verdict` like recon and record how many unique findings held up in `--comment`.

## Verify

- For recon, compare each answer to the question, spot-check evidence, require direct evidence of the root cause, and verify conjectures before using them. Resolve trade-offs before implementing.
- For implementation, read contract gaps first. Adjudicate each and update the brief if you omitted an accepted rule. Check warnings and diff scope, repository instructions, and behavior and boundary coverage. Use artifact logs as acceptance evidence when they match the commands and diff. Rerun if logs are missing, stale, or your review changed the code.
- Delegate end-to-end verification after authorized external writes are complete. Have the executor query APIs, databases, or pages and collect evidence. Verify external claims about codes, limits, and protocol fields against the real dependency.
- When an executor stops, distinguish failed assumptions from a mistaken brief. Repair the brief and resume when appropriate. If two rounds of rework fall short, take over or split recon again.

## Ledger

`dispatch.sh` calls `ledger.py auto` by default for Lead and executor identity, elapsed time, diff stats, and other objective fields. Score every verified round, including stops and timeouts, using the template printed by dispatch:

```text
$DG/ledger.py note <run-directory> --verdict <pass|partial|fail|stop> [--cause <brief|env|capability|right_stop>] [--gap <scope|undecided|fact|external|conflict> --gap-detail "..."] [--hand-fixed] --level <低|中|高> --task "..." --comment "..."
```

The script expects literal `低`, `中`, and `高` for `--level` (low / medium / high), and the exact verdict, cause, and gap enums above. Use `--gap-detail` for the specific missing rule and `--comment` for other context. Run `note` separately without redirection or chaining to expose argument errors. `RESUME=` and `TASK=` refuse unscored rounds unless explicitly overridden with `ALLOW_UNSCORED=1`. Mark `--hand-fixed` only for substantive logic, integration, test, or rollback changes by the Lead.

Score code review after final verification and design review after the decision. Use `--accepted N --rejected N --missed N`. Judge the report itself: pass is usable, partial useful with important misses or false alarms, and fail unusable. Omit cause on reviews.

For a focused review, model switch, or weekly agent-retro, use:

- `$DG/ledger.py stats --since <date> [--by-model] [--by-lead]` for first-pass outcomes, reviewed versus unreviewed implementation, review adoption and misses, and model comparisons.
- `$DG/ledger.py efficiency --since <date>` for execution efficiency and token distribution across three hosts.
- `$DG/timing.py --since <date>` for dispatch timing and outcomes, including dispatch after nudges.
- Diagnose slow rounds individually. Environment failures point to sandbox, credentials, or network issues. Many commands without environment failures or `brief` rework point to overly broad scope, vague stop criteria, or unverified facts. Persistently little offloaded work warrants checking for missed dispatches.

Store findings and specifics in the private retrospective. Put local restrictions and model choices in `envelope.local.md` and `agent-lead.json`. Share general principles and script fixes in this repository and run `bash scripts/check_public.sh` before committing.
