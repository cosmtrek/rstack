# Retrospective Change Ledger

Record one change per row and update the outcome in later retrospectives. The retrospective evaluation in `references/tune.md` also uses this ledger.

Statuses include `待验证` (pending verification, the literal used by existing ledgers), effective, partly effective, ineffective, reverted, and rejected. Keep a row for rejected changes and use a U prefix for changes made by the user.

| Week | ID | Change (dynamic or static and layer) | Problem | Evidence to check | Status | Outcome notes |
|---|---|---|---|---|---|---|
| 2026-W03 | C1 | Example: the `force-push-main` hook blocks `git push --force` to main (dynamic, feedback layer) | Example: a force push overwrote another person's commits | Hook matches and overrides, replay R001 | 待验证 | Remove this example before recording changes |
