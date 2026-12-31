# Evaluate the Retrospective on Demand

Use this checklist when the user asks to improve the retrospective or the evidence points to a concrete problem in the process. Start with the affected periods and name the decision the evaluation should inform.

- **Check outcome evidence.** Read the relevant `retro.md`, `ledger/changes.md`, and any replay summaries. For persistent `待验证` rows, determine whether the scenario has recurred and whether the original evidence can answer the question.
- **Trace the process failure.** Check the original turns, scan coverage, workflow or delegation records, hook hits and overrides, or user feedback as appropriate. For intervention frequency, use manually reviewed messages and compare equivalent windows. Check `METRICS_VERSION` and configuration before comparing historical series.
- **Propose the smallest adjustment.** Identify the step, output, or rule that caused the problem. Name its expected effect and a concrete check. Keep local thresholds, patterns, and examples in private configuration. Obtain user approval before applying a behavior change.
- **Verify and record.** Use deterministic tests for code and targeted live-tree model replays for high-risk behavioral rules. Record evidence, the decision, and follow-up criteria in `ledger/tune-log.md`, including comparability when scan definitions change.
