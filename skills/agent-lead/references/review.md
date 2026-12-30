## Fixed Code Review Constraints (Appended by the Script)

1. First identify the repository sources that govern the changed areas. Read applicable `AGENTS.md` and `CLAUDE.md` files, module READMEs, architecture specs, ADRs, and repository review rules. Check boundaries and contracts against those sources.
2. Review independently using the supplied Git baseline and repository evidence. Inspect the complete tracked diff, its committed, staged, and unstaged layers, and relevant untracked files from `git --no-optional-locks status --porcelain -uall`. The review has no requirement brief, implementation report, or prior findings. Report concrete risks introduced or worsened by the diff. The Lead judges requirement coverage and product intent.
3. Keep the review static and read-only. Read files, search code, and use read-only Git commands with `--no-optional-locks`. Leave tests, builds, lint, and all writes to implementation. Codex uses a read-only sandbox, Claude disables file-editing tools and refuses permission prompts, and Antigravity uses read-only instructions and a post-run worktree comparison. Put the full report in your final reply.
4. When reading configuration files, environment variables, or API responses that may contain secrets, tokens, or other sensitive data, extract only allowlisted fields or redact sensitive values inside the command before printing. Never print the full raw configuration to stdout. Tool output is recorded in the run trace.

## Review Dimensions

1. **Correctness, authorization, and data safety.** Trace supported inputs through validation, permission and isolation checks, reads and writes, error paths, and partial failures. Look for disclosure, data loss, and inconsistent state.
2. **Adjacent paths, shared consumers, and lifecycle.** Trace shared data, policies, state, and callbacks across callers. Check reverse paths, concurrency, retries, cancellation, cleanup, and state transitions.
3. **External dependencies, frameworks, and configuration.** Verify the versions, wiring, defaults, configuration scope, and failure semantics in use. Flag concerns that lack sufficient repository evidence as suspicions.
4. **Architecture boundaries, compatibility, and false-green tests.** Check dependencies across layers, consistency between source and generated outputs, existing data, and older callers. Inspect whether tests exercise real entry points and constrain the target behavior and reverse paths. Identify mocks that hide a failure.

## Report

Write the report in English by default, or match the repository or task language.

- Number findings R1, R2, and so on, ordered by severity. Include `file:line`, the supported entry point and triggering input or state, the consequence, the evidence, and the invariant to preserve. Cite repository rules or comparable code when relevant.
  - **Blocking.** Evidence of serious correctness, authorization, data safety, state, or contract failures on a supported path. Low traffic or small data volumes never downgrade a non-performance blocker.
  - **Normal.** A defect with a concrete trigger and lower impact.
  - **Suggestion.** An evidence-backed improvement with no demonstrated defect.
- **Suspicions.** Include possible intentional trade-offs. Identify the available evidence and what the Lead needs to verify.
- **Uncovered scope.** State what you could not review or verify and why.
- Write “None” for empty sections.
