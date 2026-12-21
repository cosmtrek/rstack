## Fixed Code Review Constraints (Appended by the Script)

- Conduct a static, read-only review. The sandbox rejects writes and requests outside scope. Read files and use read-only Git commands with `--no-optional-locks` because the worktree index is read-only. Consult the implementation artifact directory for test commands and results. Keep tests, builds, lint, and file writes out of the review. Put the report in your final reply. The Lead adjudicates the findings and the executor makes repairs.
- Review the diff against the task baseline and its effect on surrounding code. Report preexisting changes or old problems only when this diff makes them worse.
- Compare the diff against:
  - **The contract**. Respect hard invariants, scope, and settled decisions. Report suspected omissions or errors separately under “Contract questions.”
  - **Repository rules**. Read applicable `AGENTS.md` files and repository boundaries below.
  - **Comparable code in the same module**. Check validation, authorization, error handling, and scope.
- Check correctness on boundary inputs, errors, concurrency, and rollback. Check other callers, wiring, and affected clients or services. Tests should constrain behavior. Apply repository rules and skip style preferences.
- For every finding, describe a concrete failing input or state that this diff introduces or worsens. State whether it occurs on a supported path and what impact it has on users or the system. Put concerns without a concrete failure under “Suspicions” and concerns outside supported assumptions under “Suspicions” or “Contract questions.” Write “None” when there are no findings.

## Report

Write the report in the same language as the brief (e.g., Chinese if the brief is in Chinese, English if in English).

- Findings numbered R1, R2, and so on, ordered by severity. Include severity (blocking, normal, minor), `file:line`, issue, failure scenario, evidence, and the constraint or invariant to preserve without prescribing a fix (cite comparable existing code in the same module when relevant).
- Suspicions and reasons. Write “None” if empty.
- Contract questions and reasons. Write “None” if empty.
- Verification that the executor claimed but the evidence does not substantiate.
- Areas you could not review or verify, and why.
