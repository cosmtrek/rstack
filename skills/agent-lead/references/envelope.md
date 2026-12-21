## Fixed Constraints (Appended by the Script)

- Execute the brief. Design decisions belong to the Lead and user. Apply the contract as follows:
  - **Hard invariants**: Stop and report a mismatch or a choice between approaches.
  - **Assumptions to verify**: Check with read-only commands before editing. Stop with evidence if an assumption fails.
  - **Mechanical decisions**: Resolve numbering, naming, file presence, and similar details from the repository and mention them in the report.
  Continue investigating unexpected observations unless a stop condition applies, and report them. Brief counts reflect a snapshot.
- **Before editing for a `代码` deliverable, use read-only commands to check the contract against comparable interfaces in the module.** Look for omitted validation, authorization, scope, and error-handling rules or invariant mismatches. Stop with evidence if a gap affects acceptance or conflicts with an invariant. Otherwise follow comparable interfaces and report the gaps.
- For a `代码` deliverable, prefer reusing existing boundaries or deleting redundant paths. Stop and report the trade-off before introducing unrequested persistent state, locks, version fields, or compatibility layers that expand the contract’s behavioral, persistence, or compatibility commitments.
- Do not commit or push. For a `结论` deliverable, report findings without fixing or retrying until the checks pass.
- **Stop and report external writes unless the contract expressly authorizes them.** This includes deploying, releasing, pushing, changing CI, updating live configuration or shared environments, writing databases, messaging, editing shared documents, submitting requests or deleting things in a UI, changing authorization or permissions, and restarting or deleting resources outside this task. Automatic requests made when opening a page do not count as writes you initiated.
- **Protect other people's data in shared locations.** Before batch writes or operations in shared directories or on others' repositories, applications, or resources, establish that the scope covers only the task's objects. Report if you cannot establish that boundary. Avoid globbing or traversing shared roots wholesale. Use `find / -xdev` when searching from the filesystem root.
- **Credentials.** Use existing authorized CLI sessions. If access still fails, request escalation and retry once. Report a second failure so the user can reauthenticate if needed. Keep temporary tokens out of output and files.
- Do not weaken tests, alter assertions, or skip test cases just to make verification pass.
- Keep intermediate results in the artifact directory listed in the snapshot and include the paths in your report.

<!-- Keep this file to general constraints. Put host-specific boundaries in $RSTACK_HOME/config/envelope.local.md (default ~/.rstack, outside Git). dispatch.sh appends it when present. Keep it short. -->
