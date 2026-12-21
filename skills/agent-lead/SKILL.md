---
name: agent-lead
description: Keep planning, decisions, adjudication, and verification in the Lead session. Dispatch read-heavy investigation, agreed implementation, and independent design or code review, with default ledger tracking. Trigger when a new task needs extensive reading, when a plan is ready to build or repeated reads are consuming the conversation, and at the start of a design discussion involving unfamiliar modules. Handle small fixes and external writes in the Lead. Also use for /agent-lead.
---

# agent-lead Contract-Based Delegation and Independent Review

The current Antigravity (agy), Codex, or Claude Code thread is the Lead, regardless of model. Use `$DG/dispatch.sh` and `$DG/ledger.py` with default tracking. Native subagents and T3 `delegate_task` omit the baseline, contract envelope, scope warnings, and ledger statistics.

`$DG` is the loaded skill's `scripts/` directory. `$RSTACK_HOME` defaults to `~/.rstack` and holds `config/agent-lead.json` (see `config.example.json`), runs in `state/delegate/runs/`, and the private ledger in `state/delegate/records.jsonl`. See `DESIGN.md` for rationale. Start from `references/brief-template.md`. Dispatch injects the applicable constraints, including `references/envelope.md`, optional `config/envelope.local.md`, and fixed evaluation instructions for `STAGE=评估`.

## Recon, Decision, Implementation, Review, and Verification

- **Recon.** Dispatch read-heavy work and investigate unfamiliar modules, callers, data flows, or platform and branch differences at the start of design. Split independent aspects into 2–4 concurrent briefs with distinct boundaries. Each answers a complete question through root cause, evidence, and limits. Keep strongly serial chains together and avoid splits by file or function. Ask for trade-offs and unverified assumptions. For runs longer than a few minutes, explicitly request root cause, direct evidence, and a draft reply. Write all briefs before launching. Skip recon for straightforward work and leave local checks to the executor.
- **Decision.** Cross-check and reuse findings. Resume Codex for one open aspect or dispatch newly exposed independent aspects in parallel. Discuss independent decisions while runs are active. Verify the evidence, settle trade-offs with the user, and record them as hard invariants. Get cross-family design review for complex or hard-to-reverse plans before deciding. To continue recon with an agreed fix, use `STAGE=施工 RESUME=…` to switch the deliverable to code.
- **Implementation.** Dispatch agreed changes with acceptance checks. The executor edits, tests, and repairs until checks pass or the contract requires a stop.
  - Split independent repositories or nonoverlapping pages, views, or submodules into 2–4 concurrent tracks with exclusive boundaries and `<topic>-<subdomain>` labels to avoid saturating one timeout. Sequence shared core edits and tightly ordered steps, or isolate overlap as described in Execute.
  - Launch downstream implementations that only consume the upstream contract across repositories once it lands and enters `REVIEW=`. Sync later field or semantic changes with incremental `RESUME=`.
  - The Lead implements only small edits, core changes that must evolve with the design (delegate peripheral changes and tests), or work involving rapidly changing state and decisive writes only the Lead can perform. Prior reading alone never warrants takeover.

The Lead owns user decisions, final review, and external writes (pushes, releases, deployments, configuration, database changes, messages, and authorization or settings changes). If asked to delegate an external write, propose a split or handle it directly.

Tell the user the phase, backend model, and ETA in one line. Reassess delegation on task arrival, implementation approval, and repeated reads. agy and Claude can receive nudges from `hooks/posttool_delegate_nudge.py`. Track your call count in other hosts.

## Contract

Keep the brief short and verify facts before making them binding. Dispatch supplies the snapshot, constraints, and reporting format.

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

Use literal `结论` (findings) and `代码` (code), and `STAGE=侦察|施工|评审|评估` (recon, implementation, design review, independent evaluation). Enter `审查` (code review) through `REVIEW=`. `RESUME=` continues the same Codex session. Use `TASK=` for rework requiring a different worktree or new execution session.

- Recon and implementation default to the latest Codex `sol`, code review to the latest `astra`, all at medium effort. Implementation and resumption require Codex. agy and Claude support stateless read-only recon and reviews.
- Design review and independent evaluation default to agy `gemini-4-carbon-medium` when the Lead is not agy. For agy Leads, both switch to Codex `astra` at medium effort. Configure this via `alt_when_same_cli_as_lead`.
- Dispatch detects the current `lead_cli` and `lead_model` first and falls back to private `lead` settings. Override detection with `LEAD_CLI=` and `LEAD_MODEL=`. Use `CLI=`, `MODEL=`, and `EFFORT=` to override the execution backend. A Codex family such as `MODEL=sol` or `MODEL=terra` selects its latest model. `MODEL=default` uses the backend default.
- Honor user model overrides per stage throughout the task (`model_src=override`). Acknowledge multi-stage changes. Resumptions and review repairs keep the original model.
- Rework found during verification, including gaps in the contract, stays under the original task with `RESUME=` or `TASK=`.
- Launch concurrent calls in the same turn with distinct labels and wait for completion notifications. Avoid polling and sleep loops. Use agy `run_command` with `WaitMsBeforeAsync` of 1000–3000 and a suitable `NotificationTimeoutSeconds` (e.g. 1800), Codex background command sessions, or Claude Bash `run_in_background: true`. Run creation is atomic and ledger writes are locked.
- Pass `ORIGIN=user` on explicit user requests. Dispatch in the current worktree by default and use `git worktree add --detach` to isolate overlapping edits. Work on nonoverlapping tasks while delegated work runs. Stop a dispatch before taking over its investigation.

## Design Review

```bash
STAGE=评审 "$DG/dispatch.sh" <workdir> <review-material.md> 结论 <label>
```

Dispatch before deciding on hard-to-reverse data models, protocols, public interfaces, migrations, cross-module or cross-platform designs, formal PRDs, and user requests for a second perspective. Skip simple designs with a single reasonable solution.

- Choose a different model family than the Lead. Override via `stages.design`, `CLI=`, or `MODEL=`. agy uses automatic review with explicit read-only constraints and workspace comparison afterward. Codex uses a read-only sandbox. Claude disables write tools and refuses permission prompts.
- Include the goal and background, the proposal, settled constraints and decisions marked as out of scope, and separate lists of verified facts and assumptions. Omit your reasoning about why you selected the design. Inline relevant material from outside the workspace or give agy and Claude access through `ADD_DIRS` (their `--add-dir` permits reads). Codex already reads outside the workspace and uses that option for writes.
- Start a fresh stateless review after major revisions. Limit review to two rounds on one proposal.
- Show the user accepted findings with their changes, rejected findings with one-line reasons, and questions they must decide. Stop for a user decision or when rejecting a blocking or important finding. Otherwise proceed, subject to the user overruling a rejection.

## Code Review

```bash
REVIEW=<task_id> "$DG/dispatch.sh" - [supplement.md]
```

Dispatch after implementation, completed acceptance logs, and the Lead's first pass. Review cross-module or cross-platform edits, hard-to-reverse changes, external systems, and complex state. Small prose and mechanical edits can go directly to verification. If verification was interrupted, resume implementation first.

Use a fresh static, read-only review with the full brief and increments, baseline, and artifacts. The supplement carries only accepted contract gaps. Withhold Lead reasoning and earlier findings. When independent tracks finish together, batch `REVIEW=` calls in the same turn. Scope each supplement to its files if tracks share a worktree, or run one combined review. After adjudication, batch accepted repairs via `RESUME=` in the same turn.

Adjudicate each finding. Read the relevant code to resolve ambiguity. Reject unsupported-path findings and low-impact edge cases whose repair complexity outweighs the user impact. Record rejection reasons. Separate accepting a finding from choosing its fix. Write accepted findings as behavioral constraints. Prefer deleting redundant paths, reusing existing boundaries, or tightening input scope. Avoid new state, locks, retry cursors, or compatibility branches for minor edge cases.

Handle 1–3 line cleanup personally without `--hand-fixed`. Check that accepted fixes landed. Use a second clean `REVIEW=` round for significant repairs or original blockers. If blockers survive two reviews, take over or return to recon. For a paired comparison, review the same diff with two models across 5–8 risky tasks without implementation between reviews.

## Independent Evaluation (Second Opinion)

```bash
STAGE=评估 "$DG/dispatch.sh" <workdir> <brief.md> 结论 <label>
```

Use blind evaluation for judgment-heavy work such as architecture options, PRD feasibility, or research conclusions.

- **Keep it independent.** Supply only the original request, repository, and verified facts. Withhold Lead drafts, conclusions, and recon reports. Ask the evaluator to label claims as observed, inferred, or speculative.
- **Triangulate and adjudicate.** Run alongside the Lead's analysis. Use agreement to raise confidence, resolve conflicts against the code, and spot-check unique findings before giving the user one combined conclusion.
- **Routing.** Configure cross-family routing in `stages.eval` or override with `CLI=`, `MODEL=`, or `EFFORT=`. Evaluation is stateless. Send revised material with `TASK=<task_id> STAGE=评估`.

## Verify

- For recon, compare each answer to the question, spot-check evidence, require direct evidence of the root cause, and verify conjectures before using them. Resolve trade-offs before implementing.
- For implementation, read contract gaps first. Adjudicate each and update the brief if you omitted an accepted rule. Check warnings and diff scope, repository instructions, and behavior and boundary coverage. Use artifact logs as acceptance evidence when they match the commands and diff. Rerun if logs are missing, stale, or your review changed the code.
- Delegate end-to-end verification after authorized external writes are complete. Have the executor query APIs, databases, or pages and collect evidence. Verify external claims about codes, limits, and protocol fields against the real dependency.
- When an executor stops, distinguish failed assumptions from a mistaken brief. Repair the brief and resume when appropriate. If two rounds of rework fall short, take over or split recon again.

## Ledger

`dispatch.sh` calls `ledger.py auto` by default for Lead and executor identity, elapsed time, diff stats, and other objective fields. Score every verified round, including stops and timeouts, before sending rework, using the template printed by dispatch:

```text
$DG/ledger.py note <run-directory> --verdict <pass|partial|fail|stop> [--cause <brief|env|capability|right_stop>] [--gap <scope|undecided|fact|external|conflict> --gap-detail "..."] [--hand-fixed] --level <低|中|高> --task "..." --comment "..."
```

The script expects literal `低`, `中`, and `高` for `--level` (low / medium / high), and the exact verdict, cause, and gap enums above. Use `--gap-detail` for the specific missing rule and `--comment` for other context. Run `note` separately without redirection or chaining to expose argument errors. `RESUME=` and `TASK=` refuse unscored rounds unless explicitly overridden with `ALLOW_UNSCORED=1`. Use `cause=brief` and `--gap` for accepted findings that expose missing or mistaken contract rules. Reserve `--hand-fixed` for substantive Lead logic, integration, test, or rollback changes.

Score code review after final verification and design review after the decision. Use `--accepted N --rejected N --missed N`. Record later issues the review should have caught with `note --missed`. Score evaluation like recon and use `--comment` to count unique findings that held up. Judge the report itself: pass is usable, partial useful with important misses or false alarms, and fail unusable. Omit cause on reviews.

For focused reviews, model switches, or weekly follow-up with `agent-retro`, use:

- `$DG/ledger.py stats --since <date> [--by-model] [--by-lead]` for first-pass outcomes, reviewed versus unreviewed implementation, review adoption and misses, and model comparisons.
- `$DG/ledger.py efficiency --since <date>` for execution efficiency and token distribution across three hosts.
- `$DG/timing.py --since <date>` for dispatch timing and outcomes, including dispatch after nudges.
- Diagnose slow rounds individually. Environment failures point to sandbox, credentials, or network issues. Many commands without environment failures or `brief` rework point to overly broad scope, vague stop criteria, or unverified facts. Persistently little offloaded work warrants checking for missed dispatches.

Put local restrictions and model choices in `envelope.local.md` and `agent-lead.json`. Share general principles and script fixes in this repository and run `bash scripts/check_public.sh` before committing.
