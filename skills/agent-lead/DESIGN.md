# agent-lead Design Notes

English | [中文](../../docs/zh/skills/agent-lead/DESIGN.md)

These notes explain the rules in `SKILL.md`. Originally called `claude-lead`, the skill was generalized so any main model in Antigravity (agy), Codex, or Claude Code can be the Lead. Configuration lives in `$RSTACK_HOME/config/agent-lead.json`. The division of responsibilities, contract fields, cross-family reviews, and ledger feedback loop carry across hosts. The conclusions come from actual delegation records with case details, IDs, and business names removed. Other environments will yield different counts.

The current day-to-day setup uses Antigravity (`agy`, for example `gemini-4-neon-high`) as Lead, Codex `sol` for implementation, and Codex `astra` for code review and cross-family design review. All three harnesses remain supported.

## 1. Separate the Lead and Executor

- Cache reads dominated Lead costs in sampled end-to-end implementation sessions, at roughly 80% of equivalent cost. Larger contexts and more turns make those reads expensive. Offload investigation and debugging turns.
- Reading code used roughly 40% of the work, read-only queries another 15%, and builds, tests, and end-to-end verification another 20%. Edits were a single-digit percentage. Have the executor establish facts and the Lead decide what to do before implementation.

## 2. Trigger by Work Type and Timing

- Early instructions to delegate on large workloads seldom fired. Models decide incrementally and have no reliable way to predict workload or count their current context against a threshold.
- Task types such as investigation, inventory, long proposals, branch comparisons, and caller discovery give more reliable triggers. Check on receipt, when an implementation decision is made, and when design discussion starts.
- Specialized skills can trigger before delegation is considered. Adding dispatch rules to each creates tight coupling. Put the decision in `global/AGENTS.example.md` once and let specialized skills focus on how to do the work.
- Use runtime nudges on Antigravity (agy) and Claude Code from `hooks/posttool_delegate_nudge.py` and retrospective coverage across all three harnesses via `scripts/timing.py` and agent-retro. They look for sessions with at least 60 read-only calls and zero dispatches. Historical replay showed a threshold of 25 reached 26 of 27 missed sessions, compared with 24 of 27 at 30, with no observed cost from earlier recon.

## 3. Most Rework Came from the Brief

Ledger causes are `brief`, `env`, `capability`, and `right_stop`. Implementation rework concentrated in `brief`:

| Gap | Example | Approach |
|---|---|---|
| `scope` | Explicit file lists missed callers, wiring, generated outputs, or corresponding validation | Define behavioral scope and a starting point. Include other entry points by default |
| `undecided` | Work rightly stopped when it encountered a trade-off | Identify decisions and settle what you can before dispatch |
| `fact` | Guessed migration number, nonexistent file, or stale snapshot | Let the executor resolve mechanical details. Capture the snapshot at dispatch |
| `external` | Offline checks passed but the real integration failed | Include a real smoke check |
| `conflict` | The brief contradicted fixed constraints | Reject conflicting briefs at dispatch, such as a `代码` brief directing artifact writes to `/tmp` |

Avoid turning unverified environment assumptions into hard invariants. Have the executor verify them against comparable interfaces before editing. Ask for a preflight contract-gap check that stops on acceptance conflicts and follows existing conventions for other gaps. Verify this part of the report first.

## 4. End-to-End Recon and Same-Turn Fan-Out

A “stop when you find evidence” rule can yield the first error without its cause. A fixed lookback can make the executor search an arbitrary period exhaustively. Define the question that needs answering and let the executor determine the necessary range.

Cross-harness records showed that even Leads with parallel tools tended to put unrelated questions or investigations across platforms or layers into one serial brief. That increased elapsed time and caused shallow investigations and repeated recon. Split independent aspects into 2–4 calls in the same turn with different topic-aspect labels. Each assignment needs enough context to identify a root cause and evidence on its own. Keep serial chains together and avoid splits by file or function.

## 5. Boundaries on Delegation

Changing state such as authorization or configuration quickly makes an executor's snapshot stale and can duplicate work. Keep such tasks with the Lead, along with decisive writes that only the Lead can perform. If explicitly asked to delegate one, briefly propose a split or handle it directly.

## 6. Dispatch Lessons

- The brief is copied into the run directory. Review the copy the executor actually received.
- A manual `pgrep -f <run-directory>` wait loop matched itself. Use background calls and completion notifications.
- Bash reading a modified `dispatch.sh` mid-run caused failures and missing records. The script body sits in `main`.
- Passing a run directory as a session ID silently opened a fresh context. `RESUME` accepts a task ID or run directory, checks the ID format, and warns if it fails to resume the original session.
- `codex exec resume` does not accept `-s / -C / --add-dir` or inherit initial writable permissions. Specify `-c sandbox_mode` and `writable_roots` explicitly.
- Read-only home directories prevented credential refreshes, worktree index locks, writes to shared Git objects, shared package/build caches (which pushed subagents to recreate `uv-cache` / `venv` copies inside each run directory), and fnm symlink updates. Allow existing credential-free shared caches (`go-build`, `golangci-lint`, `uv`, `pip`, `pnpm`, `npm`, `node`, `pre-commit`, `fnm_multishells`) automatically without creating them, use `DELEGATE_WRITABLE` / `writable_dirs` for host-specific paths, and scope Git access to the relevant worktree Git directory and shared `objects/`.
- Fast capacity errors can yield no output. Retry once automatically.
- Artifacts in /tmp escaped verification. Use the assigned run directory. Dispatch rejects `代码` briefs that direct artifact writes to `/tmp`.

## 7. Ledger Definitions

- Group rounds by task. Rework keeps the original ID through `RESUME` or `TASK=`, so multiple attempts do not count as multiple first passes. Dispatch rejects a same-day label collision because it could also resume or review the wrong session.
- Attribute tasks to the window of their first round and count only rounds before the end of that window. Report prior tasks reopened this period under `reopened` or first-pass rates will be inflated.
- Refuse resumption when the previous round lacks a score. Quickly stopped attempts, often the most important contract-gap evidence, easily go unscored. Use explicit `--gap` enums and `--gap-detail` for free text. Redirecting ledger errors previously hid missed notes.
- Share a file lock between `auto` append and `note` rewrite. Replace the rewritten ledger atomically to avoid overwriting concurrent entries.
- A first pass is one successful round without substantial Lead repairs. Use `--hand-fixed` for substantive repairs. Smoke labels beginning with `smoke` are omitted from efficiency measures.
- Compare token usage between the three main hosts and executors after excluding subagents, bots, and headless dispatches. The comparison measures workload distribution, with pricing treated separately. Low delegated share warrants checking for missed dispatches.

## 8. Independent Code Review

First-pass implementation was below 20% in the ledger sample. Nearly half of tasks had Lead fixes, but only around 30% of those were issues static review could catch: logic bugs, missing work on another side, or deleting still-needed material. The rest were incomplete checks after environment failures, 1–3 line adjustments, and device or eval regressions. Review risky work with complete logs and mark only substantive hand fixes.

- Use a separate model family for independent perspective. The Lead checks consistency with intent, scope, affected surfaces, and complexity.
- Adjudicate before giving feedback to the executor, which otherwise tends to implement false findings literally. Give the reviewer the actual contract and accepted gaps, without the Lead's reasoning, to avoid bias and spurious objections.
- Findings explain the failure's impact and the constraint to preserve so a reviewer's suggested fix cannot anchor the repair. The Lead filters out low-impact edge cases whose repair complexity outweighs their impact and chooses repairs separately from accepting findings, favoring deletion or reuse over new state or locks. `RESUME=` code prompts repeat the stop rule so a repair that would expand the contract's commitments returns to the Lead for a design decision.
- Start with a clean context each time, including re-review. Reuse the same diff across reviewers for paired comparisons, since isolated tasks are hard to compare.
- Read-only sandboxes can block Node or Go cache writes. Keep tests with implementation. Code review stays static and refuses writes.
- Score review adoption, rejection, and misses separately. Compare hand-fix rates for reviewed and unreviewed work without counting review as implementation rework.

## 8.1 Independent Evaluation: Blind Second Opinion

- Design and code review check an existing proposal or diff within the author's framing. In paired trials, a blind evaluation given only raw requirements and the repository built its own mental model and surfaced facts missed by both the Lead and a reviewer reading the Lead's draft.
- Because the two stages address different failure modes—review calibrates a draft while independent evaluation uncovers blind spots—`STAGE=评估` is dispatched separately with the same cross-family routing and stateless isolation, while retaining a recon-like run artifact directory for intermediate outputs.
- Independent evaluation reports tend to be longer and contain more speculation, so the Lead spot-checks unique claims before merging them rather than forwarding the report verbatim.

## 9. Design Review Across Hosts

Independent review before approval can catch proposal errors that implementation review cannot. Use a model family different from the current Lead. Design review and independent evaluation share cross-family routing. See [config.example.json](config.example.json) and the [setup guide](../../docs/setup.md#supported-harnesses) for defaults and overrides. Dispatch logs the detected or configured Lead CLI and model for `ledger.py stats --by-lead` and weekly quality comparisons.

- Keep stateful implementation with Codex because its `workspace-write` and `writable_roots` provide clear boundaries. agy and Claude handle stateless read-only recon, design review, code review, and independent evaluation. `RSTACK_DISPATCHED=1` blocks recursive dispatch.
- Review the proposal and settled constraints without the Lead's derivation. Start fresh each time and adjudicate findings before updating the design. Explain rejected findings to the user because the Lead is deciding on feedback about their own proposal.
- agy plan mode allowed file writes and could stop for confirmation in headless mode. Allow and deny lists were brittle and could suppress output. Current agy dispatch uses the default automatic approval behavior, read-only instructions, and a post-run workspace comparison with warnings.
- For agy, `-p` consumes the next argument as the prompt. Put the prompt last and use a file for long material. Require the final reply to include the report because the host tends to create artifacts and return only links. Parse with `\x1f` because `\t` is IFS whitespace and can shift fields when the session ID is empty.
- A Carbon review of this design identified several script issues. Nine of ten findings were adopted fully or partially.

## 10. Approaches Considered

- A strictly planning-only Lead would worsen contracts when hands-on details are needed and impose cold starts on tiny fixes. Implementation normally goes to the executor with three explicit exceptions.
- Automatic post-dispatch acceptance reruns would duplicate the executor's checks.
- Redundant routing is useful for high-risk root-cause work with paired models on the same question. Routine recon splits independent aspects.
- Automatically escalating reasoning during rework may help `cause=capability`. Gather evidence first.
