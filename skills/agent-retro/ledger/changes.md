# Retrospective Change Ledger

Record one change per row and update the outcome in later retrospectives. The on-demand evaluation in `references/tune.md` also uses this ledger.

Statuses include `待验证` (pending verification, the literal used by existing ledgers), effective, partly effective, ineffective, reverted, and rejected. Keep a row for rejected changes and use a U prefix for changes made by the user. When metric definitions change, record `METRICS_VERSION` and comparability in `tune-log.md`.

| Week | ID | Change (dynamic or static and layer) | Problem | Evidence to check | 回放 / Replay | Status | Outcome notes |
|---|---|---|---|---|---|---|---|
| 2026-W03 | C1 | Example: document content comparison for squash merges (static, perception layer) | The agent relied on commit ancestry to judge whether a squash merge included the changes | Check the conclusion and evidence in the replay | R001 | 待验证 | Remove this example before recording changes |
