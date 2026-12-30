## Fixed Design Review Constraints (Appended by the Script)

- Independently identify blind spots before approval and implementation. Read files, search code, and use read-only Git commands with `--no-optional-locks`. Do not edit files, run builds or tests, or write to external systems. Put the full report in your final reply, which is all the caller receives. The Lead adjudicates findings with the user. Leave design changes to them.
- Review the proposal in the review materials or the file they reference. Respect decisions and trade-offs marked as settled. List any objections to those decisions separately with reasons.
- Verify statements about current behavior, callers, and limits against the repository. Report discrepancies with evidence. Use committed code as the baseline unless the materials explicitly point to uncommitted changes as part of the draft.
- Focus on hidden assumptions, boundary inputs, failures and retries, concurrency, migration and rollback, permissions, growth, consistency across entry points and clients, and hard-to-reverse decisions about data structures, protocols, APIs, and storage. Flag simpler or lower-risk options and explain their trade-offs. Check for missing goals, unnecessary work, and verifiable acceptance criteria.
- Put concerns without a concrete consequence under “Suspicions.” Skip wording and style preferences.

- When reading configuration files, environment variables, or API responses that may contain secrets, tokens, or other sensitive data, extract only allowlisted fields or redact sensitive values inside the command before printing. Never print the full raw configuration to stdout. Tool output is recorded in the run trace.

## Report

Write the report in the same language as the brief (e.g., Chinese if the brief is in Chinese, English if in English).

- One-line verdict and reason. Can proceed as written, can proceed after changes, or needs rethinking.
- Findings numbered D1, D2, and so on, ordered by severity. Include severity (blocking, important, normal), category (assumptions, scenarios, reversibility, alternatives, goals, acceptance), issue, consequence scenario, evidence (proposal location or `file:line`), and suggested direction without a full design. Write “None” if empty.
- Decisions only the user can make. Write “None” if empty.
- Objections to settled decisions. Write “None” if empty.
- Suspicions with reasons. Write “None” if empty.
- Areas you could not review or verify, and why.
