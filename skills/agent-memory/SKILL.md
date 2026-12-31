---
name: agent-memory
description: Look up and submit durable facts, preferences, and decisions shared across agents. Use rstack-memory find for prior decisions, environment coordinates, and cross-project preferences, and rstack-memory note for information worth keeping across sessions. Triggers include agent-memory.
---

# Shared Memory Across Agents

- Search with `rstack-memory find <word> [word…]`. Results matching all terms rank first, then by entry name, description, alias, filename, and body. Use `--here` to prioritize the current project while including global entries, `--topic <project>` to restrict the project, and `--global` to search global entries alone or alongside `--topic`. Results show the confirmation date, description, and absolute path. `[待核实]` is the CLI's literal marker for entries awaiting verification.
- Browse the top-level `MEMORY.md` and `projects/<current-repository>/MEMORY.md`, then open individual entries as needed. The top index lists `global/` entries and project links. The project index shows the direction and local entries. Directory determines scope and `type` describes the entry's content.
- The nightly scan captures facts users confirm in conversation. If a user asks all agents to remember something, or you verify a fact the conversation does not contain, use `rstack-memory note <content>` with the reason, or pass it on standard input. Notes are consolidated the next day. Claude continues using its own automatic memory and need only record each fact once.
- Apply shared instructions, repository reality, the agent's native memory, and global memory in that order. Claude keeps its native project memory.
- Put rules in shared instructions and recurring failures in retrospectives. Keep credentials, third-party private data, original conversation text, task progress, one-off arrangements, and code details out of memory.

Write the claim first. Use `**Why:**` for the rationale and `**How to apply:**` for application guidance, with blank lines separating paragraphs.

- `user` covers roles, expertise, background, and cross-project preferences such as language and communication. Both sections are optional.
- `feedback` covers general corrections, standing authorization, and practices the user specifies for future work. Skip one-off corrections, decisions, and permissions. New entries require rationale and application guidance. Existing rationale-only entries remain readable.
- `project` covers project preferences, reasons invisible in code, rejected options and reopening conditions, cross-repository or environment agreements, release and operations boundaries, ownership, and goals or deadlines with absolute dates. Rationale is required and application guidance is optional.
- `reference` covers hosts, dashboards, channels, accounts, entry commands, and important pitfalls. Lists of around 15 lines are fine. Put longer procedures in repository documentation. Both sections are optional.

Maintainers can preview with `rstack-memory run --dry-run`, inspect the read-only `rstack-memory status` (including the `reconciled` flag), and undo with `rstack-memory revert <batch|entry-path>`. After fixing a publishing problem, use `rstack-memory rescan <batch>` to reread sessions that produced no published entry on the next run with `--since`. Use `rstack-memory run --since <start> --until <date>` for chronological day-by-day backfills.

Private data lives in `${RSTACK_HOME:-$HOME/.rstack}/memory`. The publisher maintains entries and indexes. Candidates without a validated disposition stay with publisher state and get up to three retries, ahead of new candidates. `--dry-run` previews entry and index changes and summary statistics without writing queue state. See [DESIGN.md](DESIGN.md) when changing the pipeline or configuration.

## Verify Before Use and Correct During Work

- `user`: Use stable preferences. Follow explicit instructions for the current request. Treat a change as durable after the user confirms it.
- `feedback`: Verify scope and current instructions. Check standing authorization against current permissions and the task boundary.
- `project`: Check current repository facts, project conventions, and absolute dates. Verify evidence of renames, migrations, deletions, or expiration.
- `reference`: Check current paths, commands, entry points, and environment coordinates as needed. Verify the relevant source first for `[待核实]` entries.

If evidence contradicts an entry, run `rstack-memory report <relative-path|absolute-path-in-store|unique-filename-stem> --reason <reason> [--evidence <repository-file[:line]-or-other-reference>]`. Provide a verifiable reason and omit credentials. Each report gets its own ID and writes only to the inbox without taking the publish lock. Review groups queued reports with the same resolved entry, version, reason, and evidence. Daily incremental publishing attempts review for queued reports, literal changed repository paths in an entry, or expired dates. Maintainers can preview with `review --dry-run` (counts against model budget), scope with `review --topic <project>`, or bypass the manual rotation cooldown with `--force`. Review ties verification markers to the full entry version and preserves historical aliases. Legacy status rows without a version remain readable. The publishing flow owns entry bodies and confirmation dates.
