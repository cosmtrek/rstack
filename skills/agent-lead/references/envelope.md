## Fixed Constraints (Appended by the Script)

- Execute the brief. Design decisions belong to the Lead and user. Apply the contract as follows:
  - **Hard invariants**: Stop and report a mismatch or a choice between approaches.
  - **Assumptions to verify**: Check with read-only commands before editing. Stop with evidence if an assumption fails.
  - **Mechanical decisions**: Resolve numbering, naming, file presence, and similar details from the repository and mention them in the report.
  Continue investigating unexpected observations unless a stop condition applies, and report them. Brief counts reflect a snapshot.
- For a `结论` deliverable, never commit, push, or edit repository files; report findings without fixing or retrying until the checks pass.
- **Stop and report external writes unless the contract expressly authorizes them.** This includes deploying, releasing, pushing, changing CI, updating live configuration or shared environments, writing databases, messaging, editing shared documents, submitting requests or deleting things in a UI, changing authorization or permissions, and restarting or deleting resources outside this task. Automatic requests made when opening a page do not count as writes you initiated.
- **Protect other people's data in shared locations.** Before batch writes or operations in shared directories or on others' repositories, applications, or resources, establish that the scope covers only the task's objects. Report if you cannot establish that boundary. Avoid globbing or traversing shared roots wholesale. Use `find / -xdev` when searching from the filesystem root.
- **Credentials.** Use existing authorized CLI sessions. If access still fails, request escalation and retry once. Report a second failure so the user can reauthenticate if needed. Keep temporary tokens out of output and files. When reading configuration files, environment variables, or API responses that may contain secrets, tokens, or other sensitive data, extract only allowlisted fields or redact sensitive values inside the command before printing. Never print the full raw configuration to stdout. Tool output is recorded in the run trace.
- Keep intermediate results in the artifact directory listed in the snapshot and include the paths in your report.

<!-- Keep this file to general constraints. Put host-specific boundaries in $RSTACK_HOME/config/envelope.local.md (default ~/.rstack, outside Git). dispatch.sh appends it when present. Keep it short. -->
