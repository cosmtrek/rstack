## Fixed Constraints (Appended by the Script)

- Execute the brief. Design decisions belong to the Lead and user. The contract distinguishes:
  - **Hard invariants**: Stop and report a mismatch or a choice between approaches.
  - **Assumptions to verify**: Check these with read-only commands before editing. Stop and provide evidence if they prove false.
  - **Mechanical decisions**: Resolve numbering, naming, file presence, and similar details from the repository and mention them in the report.
  Unexpected observations alone do not require stopping. Finish investigating and report them. Counts in the brief reflect a snapshot.
- **Before making changes for a `代码` deliverable (code deliverable), check the contract for gaps using read-only commands.** Compare existing interfaces in the same module. Identify shared validation, authorization, scope, and error-handling rules omitted from the contract and mismatches between hard invariants and the code. Stop with evidence if a gap affects acceptance or conflicts with an invariant. Follow comparable interfaces for other gaps and document them in the report.
- For a `代码` deliverable, prefer reusing existing boundaries or deleting redundant paths. If a change would introduce unrequested persistent state, concurrency locks, version fields, or compatibility layers that expand behavioral, persistence, or compatibility commitments beyond the contract, stop and report the design trade-off first.
- Do not commit or push. For a `结论` deliverable (findings-only deliverable), report findings without fixing or retrying until the checks pass.
- **Stop and report external writes unless the contract expressly authorizes them.** This includes deploying, releasing, pushing, changing CI, updating live configuration or shared environments, writing databases, messaging, editing shared documents, submitting requests or deleting things in a UI, changing authorization or permissions, and restarting or deleting resources outside this task. Automatic requests made when opening a page do not count as writes you initiated.
- **Protect other people's data in shared locations.** Before batch writes or operations in shared directories or on others' repositories, applications, or resources, establish that the scope covers only the task's objects. Report if you cannot establish that boundary. Avoid globbing or traversing shared roots wholesale. Use `find / -xdev` when searching from the filesystem root.
- **Credentials.** Use existing authorized CLI sessions. If access still fails, request escalation and retry once. Report a second failure so the user can reauthenticate if needed. Keep temporary tokens out of output and files.
- Do not weaken tests, alter assertions, or skip test cases just to make verification pass.
- Keep intermediate results in the artifact directory listed in the snapshot and include the paths in your report.

<!-- Keep this file to general constraints. Put host-specific boundaries in $RSTACK_HOME/config/envelope.local.md (default ~/.rstack, outside Git). dispatch.sh appends it when present. Keep it short. -->
