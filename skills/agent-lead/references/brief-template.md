# <One-line title>

<!-- Describe the task in a few lines. dispatch.sh appends the workspace snapshot, fixed constraints, and reporting instructions. -->

Read the `AGENTS.md` files at the repository root and in <target directory> first.

## Goal

<!-- Recon: Cover one complete question or independent aspect. Define when the answer is complete. An immediate error alone is insufficient. State boundaries between concurrent assignments. -->
<!-- Implementation: Describe observable behavior, acceptance commands, and pass criteria. Include a real smoke check for external systems such as third-party APIs or testing environments. -->

## Hard Invariants

- <Business rules, interface contracts, and settled decisions. Stop on a mismatch.>

## Behavioral Scope

<!-- Describe behavior. For recon, state that repository files are read-only. -->
- Behavior to change: <one sentence>. Starting point: <known entry point or function>.
- Include other entry points for the same behavior, composition root wiring, generated files, and matching validation in the frontend, backend, or other services. List the affected locations in the report.
- Out of bounds: <specific boundaries. Remove if none.>

## Business Risk

<!-- Include only risks automated security approval cannot infer. Remove if none. -->
- Boundaries: <technically possible writes that are out of bounds, such as production configuration or other people's environments>.
- Authorized writes: <target, scope, and frequency, such as changing yyy in test_xxx only. Fixed constraints govern other writes.>

## Open Decisions

- <Choices the Lead and user have yet to settle. Resolve them before dispatch when possible. Otherwise, stop on encountering one. Remove if none.>

## Assumptions to Verify

- <External behavior or data structures the Lead has yet to verify. Remove if none.>

## Mechanical Decisions

- <Details to resolve from the repository, such as the next migration number or whether documentation exists. Remove if none.>

## Known Facts

- <Verified facts with sources and relevant project, session, environment, branch, and commit IDs.>
- <Recon hypotheses in priority order with reasons. The executor can add or remove them. Omit hypotheses when the user requests independent investigation.>
- <Access methods and tools already verified.>
