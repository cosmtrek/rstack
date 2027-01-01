---
name: agent-memory
description: Look up and submit durable facts, preferences, and decisions shared across agents. Use rstack-memory find for prior decisions, environment coordinates, and cross-project preferences, and rstack-memory note for information worth keeping across sessions. Triggers include agent-memory.
---

# Shared Memory Across Agents

- Search with `rstack-memory find <word> [word…]`. Results matching all terms rank first, then by entry name, description, filename, and body. Use `--here` to prioritize the current project while including global entries, `--topic <project>` to restrict the project, and `--global` to search global entries alone or alongside `--topic`. Results show the confirmation date, description, and absolute path.
- Browse the top-level `MEMORY.md` and `projects/<current-repository>/MEMORY.md`, then open individual entries as needed. The top index lists `global/` entries and project links. The project index shows the direction and local entries. Directory determines scope and `type` describes the entry's content.
- The nightly scan captures facts users confirm in conversation. If a user asks all agents to remember something, or you verify a fact the conversation does not contain, use `rstack-memory note <content>` with the reason, or pass it on standard input. Notes are consolidated the next day. Claude continues using its own automatic memory and need only record each fact once.
- Apply shared instructions, repository reality, the agent's native memory, and global memory in that order. Claude keeps its native project memory.
- Put rules in shared instructions and recurring failures in retrospectives. Keep credentials, third-party private data, original conversation text, task progress, one-off arrangements, and code details out of memory.

Write the claim first. Use `**Why:**` for the rationale and `**How to apply:**` for application guidance, with blank lines separating paragraphs.

- `user` covers roles, expertise, background, and cross-project preferences such as language and communication. Both sections are optional.
- `feedback` covers general corrections, standing authorization, and practices the user specifies for future work. Skip one-off corrections, decisions, and permissions. New entries require rationale and application guidance. Existing rationale-only entries remain readable.
- `project` covers project preferences, reasons invisible in code, rejected options and reopening conditions, cross-repository or environment agreements, release and operations boundaries, ownership, and goals or deadlines with absolute dates. Rationale is required and application guidance is optional.
- `reference` covers hosts, dashboards, channels, accounts, entry commands, and important pitfalls. Lists of around 15 lines are fine. Put longer procedures in repository documentation. Both sections are optional.

Use `rstack-memory run` for nightly incremental distillation. An explicit `--since <ISO date or time>` sets the scan window. A `--dry-run` previews the batch and charges model usage to the daily budget.

Use `rstack-memory status` to check the store and `rstack-memory revert <batch|entry-path>` to undo a batch or withdraw an entry. See [DESIGN.md](DESIGN.md) for publishing and recovery.
