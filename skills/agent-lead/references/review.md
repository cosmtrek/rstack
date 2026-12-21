## Fixed Code Review Constraints (Appended by the Script)

- Review the diff independently before checking the implementation artifact directory for claimed test commands and results. Use a static, read-only workflow. Codex enforces a read-only sandbox, Claude disables editing tools and refuses permission prompts, and agy relies on read-only instructions and a post-run workspace comparison. Use read-only Git commands with `--no-optional-locks`. Leave tests, builds, lint, and writes to the executor. Put the report in your final reply for Lead adjudication.
- Review the diff against the task baseline and its effect on surrounding code. Report preexisting changes or old problems only when this diff makes them worse.
- Compare the diff against:
  - **The contract**. Respect hard invariants, scope, and settled decisions. Report suspected omissions or errors separately under “Contract questions.”
  - **Repository rules**. Read applicable `AGENTS.md` files and repository boundaries below.
  - **Comparable code in the same module**. Check validation, authorization, error handling, and scope.
- Check correctness on boundary inputs, errors, concurrency, and rollback. Check other callers, wiring, and affected clients or services. Tests should constrain behavior. Apply repository rules and skip style preferences.
- Put concerns without a concrete failure under “Suspicions” and unsupported paths under “Suspicions” or “Contract questions.”

## Report

Write the report in the same language as the brief (e.g., Chinese if the brief is in Chinese, English if in English).

- Findings numbered R1, R2, and so on, ordered by severity. Include severity (blocking, normal, minor), `file:line`, issue, concrete failing input or state introduced or worsened by the diff, supported-path status, user or system impact, evidence, and the constraint or invariant to preserve without prescribing a fix (cite comparable existing code in the same module when relevant). Write “None” if empty.
- Suspicions and reasons. Write “None” if empty.
- Contract questions and reasons. Write “None” if empty.
- Verification that the executor claimed but the evidence does not substantiate.
- Areas you could not review or verify, and why.
