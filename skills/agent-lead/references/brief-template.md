# <One-line title>

<!-- Describe the task in a few lines. dispatch.sh appends the workspace snapshot, fixed constraints, and reporting instructions. Omit unused optional sections and bullets. -->

Read the `AGENTS.md` files at the repository root and in <target directory> first.

## Goal

<!-- Independent evaluation (STAGE=评估): supply only raw inputs and verified facts; withhold Lead conclusions or drafts. -->
<!-- Recon: Cover one complete question or independent aspect. Define when the answer is complete. An immediate error alone is insufficient. State boundaries between concurrent assignments. -->
<!-- Implementation: Describe observable behavior, acceptance commands, and pass criteria. Include a real smoke check for external systems such as third-party APIs or testing environments. -->

## Hard Invariants

- <Business rules, interface contracts, and settled decisions. Stop on a mismatch.>
- Limit each invariant to the task boundary. Leave third-party SDK and framework internals to verification. Put unverified error codes, fields, and existing rules under **Assumptions to Verify**.

## Behavioral Scope

<!-- Describe behavior. For recon, state that repository files are read-only. -->
- Behavior to change: <one sentence>. Starting point: <known entry point or function>.
- Include other entry points for the same behavior, composition root wiring, generated files, and matching validation in the frontend, backend, or other services. List the affected locations in the report.
- Out of bounds: <specific boundaries.>
- For parallel tracks, name each track’s exclusive files or subdomains, forbidden boundaries, and the owner of surrounding callers, fixtures, and generated outputs. Verify against the shared contract or stubs while sibling tracks are pending.

## Business Risk

<!-- Include only risks automated security approval cannot infer. -->
- Boundaries: <technically possible writes that are out of bounds, such as production configuration or other people's environments>.
- Authorized writes: <target, scope, and frequency, such as changing yyy in test_xxx only. Fixed constraints govern other writes.>

## Open Decisions

- <Choices the Lead and user have yet to settle. Resolve them before dispatch when possible. Otherwise, stop on encountering one.>

## Assumptions to Verify

- <External behavior or data structures the Lead has yet to verify.>

## Mechanical Decisions

- <Details to resolve from the repository, such as the next migration number or whether documentation exists.>

## Known Facts

- <Verified facts with sources and relevant project, session, and environment IDs. Copy exact symbol, event/RPC, icon/registry key names, and numeric metrics verbatim from recon or code search — never paraphrase from memory.>
- <Recon hypotheses in priority order with reasons. The executor can add or remove them. Omit hypotheses when the user requests independent investigation.>
- <Access methods and tools already verified.>

---

## Resume / Repair Increment Template (RESUME)

Keep the increment short. The original contract still applies.

### Problem and Existing-Behavior Invariants

- Failure scenario: <triggering input or sequence and the current consequence>.
- Existing behavior to preserve: <supported inputs, fast paths, compatibility, or metric semantics that must survive the repair>.
- For shared data structures, policy filters, state, or callbacks, inventory all consumers and reverse paths such as cleanup, rollback, and invalidation. Check how the repair affects them.

### Code Scope

- Allowed scope: <affected modules and entry points, adjacent branches with the same root cause, and where the code belongs under repository rules>.
- Out of bounds: <shared packages, unrelated paths, or behavior outside the repair>.

### Change Logic

- State the intended mechanism and state semantics. Verify implementation details before prescribing signatures, fields, conditions, or code snippets.
- Before editing, verify actual types, supported inputs, side effects, and dependency behavior. If reuse would change an existing behavior or violate a layer boundary, isolate the repair within the agreed scope. Escalate when the mechanism or acceptance criteria must change.
