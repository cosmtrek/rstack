# Installation and Configuration

English | [中文](zh/setup.md)

## What install.sh Does

- **Links skills.** Installs `agent-lead`, `agent-retro`, and `agent-memory` in agy's `~/.gemini/config/skills`, Codex's `~/.codex/skills`, and Claude Code's `~/.claude/skills`. It skips existing skills with the same names. It honors `GEMINI_HOME`, `CODEX_HOME`, and `CLAUDE_CONFIG_DIR`. Set `AGY_SKILL_DIR`, `CODEX_SKILL_DIR`, or `CLAUDE_SKILL_DIR` to override a destination, or set it to an empty string to skip that harness's links. Empty `AGY_SKILL_DIR` and `CODEX_SKILL_DIR` also skip that harness's memory permission changes.
- **Removes obsolete symlinks.** Removes links for deleted or renamed skills, such as `bot-retro` and `claude-lead`, when they point into this repository.
- **Initializes private storage.** Creates `$RSTACK_HOME` (default `~/.rstack`) with mode 700. See [Public and Private Data](#public-and-private-data).
- **Installs a public-content check.** Adds a Git pre-commit hook to this repository. Reports and leaves an existing third-party hook in place.
- See [agent-memory](#agent-memory) for memory permissions.

Scanning and delegation use built-in defaults. To customize model routing or rules, copy the relevant `*.example.*` file to `$RSTACK_HOME/config/` and edit it there.

## Language Support

English and Chinese documentation is available. Skill instructions are maintained in English. Some CLI arguments, ledger enums, internal markers, and diagnostics use Chinese literals. Preserve documented protocol values verbatim.

Read all short user messages in `turns.tsv`. Built-in patterns mostly match Chinese and only provide optional hints for manual triage. Use [the example config](../skills/agent-retro/config.example.json) to add patterns for the languages you review.

## Environment Variables

| Variable | Purpose | Default |
|---|---|---|
| `AGENT_LEAD_CONFIG` | Lead identity defaults and per-stage Codex model and effort | `$RSTACK_HOME/config/agent-lead.json` |
| `MODEL` / `EFFORT` / `SERVICE_TIER` | Per-dispatch Codex model, reasoning effort, and service tier | Configured or built-in defaults |
| `LEAD_CLI` / `LEAD_MODEL` | Override the Lead harness and model for logging and cross-model review | Detected from the session, falling back to `agent-lead.json` |
| `TIMEOUT` | Dispatch timeout in seconds | Configured `timeout` or 1800 |
| `DELEGATE_WRITABLE` | Additional writable directories for delegation (also configurable via `writable_dirs`) | None |
| `ADD_DIRS` | Space-separated extra directories for a single dispatch or resume | None |
| `RSTACK_HOME` | Private root for config, retrospectives, and logs | `~/.rstack` |
| `AGENT_RETRO_DIR` | Retrospective directory | `$RSTACK_HOME/agent-retro` |
| `AGENT_RETRO_CONFIG` | `scan.py` configuration | `$RSTACK_HOME/config/agent-retro.json` |
| `AGY_BRAIN_DIRS` | Extra agy brain directories, colon-separated, with glob support | None (already scans `${GEMINI_HOME:-~/.gemini}/*/brain`) |
| `AGY_SKILL_DIR` | agy skill directory for `install.sh`. An empty string skips it. | `${GEMINI_HOME:-~/.gemini}/config/skills` |
| `REPLAY_MODEL` | Replay executor and judge model | Codex default |
| `MEMORY_MODEL` | Memory distillation model | agent-memory configuration |

## Supported Harnesses

| Skill or component | Antigravity (agy) | Codex | Claude Code |
|---|---|---|---|
| `agent-lead` Lead session | Yes | Yes | Yes |
| `agent-lead` execution via `dispatch.sh` | | All stages, including sandboxed implementation and `RESUME` | |
| `agent-retro` skill | Installed at `~/.gemini/config/skills` | Yes | Yes |
| `agent-memory` skill and `rstack-memory` | `settings.json` permits `note`, `find`, and memory reads | Inbox added to `writable_roots` | Yes |
| Global instructions (link to a common file manually) | `~/.gemini/GEMINI.md` | `~/.codex/AGENTS.md` | `~/.claude/CLAUDE.md` |
| Nightly memory scan | Excludes subagents and defers sessions with unknown depth | Yes | Yes |
| Session reads by `scan.py` and `turn.py` | `ag:` | `cx:` | `cl:` |
| `replay.py` | Yes | Yes | Yes |

Codex executes every dispatch stage and all model replays. Recon and implementation use the latest `sol` at medium effort by default. Code review (`REVIEW_BASE=<ref>`), design review (`STAGE=评审`), and independent evaluation (`STAGE=评估`) use the latest `astra` at high effort. Set each stage’s model and effort in [the example config](../skills/agent-lead/config.example.json) and choose a different model family from the Lead for independent review.

Code and design reviews use a read-only sandbox with approvals disabled. Recon and independent evaluation use `workspace-write` for run artifacts and follow the brief’s read-only repository boundary. Implementation and resume also use `workspace-write`.

agy sessions come from `<brain>/<conversationId>/.system_generated/logs/transcript_full.jsonl`, with `transcript.jsonl` as a fallback. The scanner reads workspace and nesting metadata from the read-only `conversation_summaries.db` one level above the brain. Without it, scanning continues, workspace coverage is unavailable, and subagents are included.

The default is `${GEMINI_HOME:-~/.gemini}/*/brain`. Add locations using `AGY_BRAIN_DIRS` or `agy_brain_dirs` in private `agent-retro.json`. The retrospective scanner also includes T3 Code’s Antigravity transcripts.

## agent-memory

- The installer links `rstack-memory` into `~/.local/bin` and creates `$RSTACK_HOME/memory/inbox/`.
- The installer backs up Codex’s `config.toml` before adding the inbox to global `writable_roots`. If the Antigravity CLI configuration directory exists, it backs up `settings.json` and grants `rstack-memory note`, `find`, and memory reads. Interactive agents submit notes through the inbox. The timer or a maintainer publishes memory via `run`. See [global/AGENTS.example.md](../global/AGENTS.example.md) for shared instructions.
- `--memory-timer` installs a user systemd timer for 03:30 daily. The first install writes a PATH that includes Node to `${XDG_CONFIG_HOME:-~/.config}/rstack/memory.env` so the service can find Codex installed via fnm or nvm. Enable and inspect it on Linux after installation.

  ```bash
  systemctl --user daemon-reload
  systemctl --user enable --now rstack-memory.timer
  systemctl --user list-timers rstack-memory.timer
  journalctl --user -u rstack-memory.service
  ```

  On macOS or other hosts without systemd, schedule `rstack-memory run` yourself with launchd or cron. If you customize `XDG_CONFIG_HOME` or `RSTACK_HOME`, align the service's `EnvironmentFile` and `RSTACK_HOME` with your installation. The shipped service reads `%h/.config/rstack/memory.env`.
- Copy `skills/agent-memory/config.example.json` to `$RSTACK_HOME/config/agent-memory.json` to customize the model, daily token budget, session sources, exclusions, and aliases. A `.no-memory` marker excludes a directory and its descendants.
- Prefix these commands with `rstack-memory`:
  - `find [--here | --topic <project>] [--global] <words…>` searches entries.
  - `note <content>` submits a note.
  - `run [--since <ISO date or time>] [--dry-run]` runs or previews the nightly increment.
  - `status` checks reconciliation and `revert <batch|entry>` rolls back a batch or withdraws an entry.

## Public and Private Data

This public repository holds general mechanisms and fixes. Keep environment-specific material under `$RSTACK_HOME`.

```text
$RSTACK_HOME/
  config/
    agent-lead.json     Lead identity, per-stage Codex model and effort, writable_dirs
    agent-retro.json    Workflow domains, wrapper matching, triage hints, session and skill sources
    agent-memory.json   Memory model, daily budget, session sources, aliases
    envelope.local.md   Local constraints appended after the common and applicable code envelopes
    denylist.txt        Extra terms for check_public.sh (project names, internal domains, etc.), one per line
  agent-retro/          Retrospective results: <year>-W<week>/, metrics.jsonl, ledger/, replays/
  memory/               Shared memory Git repository and inbox/
  state/
    delegate/           agent-lead ledger records.jsonl and run artifacts in runs/
```

- **Choose where changes belong.** Keep local rules, model preferences, regular expressions, and examples in `$RSTACK_HOME`. Put portable mechanism improvements and fixes in the repository.
- **Run the pre-commit scan.** `bash scripts/check_public.sh` scans staged files. Use `--all` or pass filenames to expand the scope. It checks paths, IPs, emails, UUIDs, long hex strings, common key prefixes, current user and host names, denylist terms, and private filenames. Mark confirmed false positives with `check-public:ignore`.
- **Keep generated data out of the checkout.** `scan.py` and `replay.py` reject output paths in the repository. `.gitignore` also excludes retrospective output and `*.local.*`.
- **Keep local records private.** Scanning reads local Antigravity, Codex, and Claude Code sessions. Reports may contain original messages, commands, paths, and environment identifiers. Retrospective and replay models receive relevant samples, prompts, and answers.
- **Nightly memory and previews use model calls.** When work reaches a model stage, `run` and `run --dry-run` send selected session excerpts, notes, or memory entries through Codex and consume provider tokens. Pattern-based filtering may miss secrets. Use `.no-memory` or configured exclusions to keep selected sessions local to the memory workflow.
- **Use the shipped templates.** The repository's `ledger/` and `replays/examples/` are templates. Store your records in `$RSTACK_HOME/agent-retro`.

## Upgrading from Older Versions

- **`claude-lead` → `agent-lead`.** Run `bash install.sh` again to remove old links into this repository and link `agent-lead` into all three harnesses. `$RSTACK_HOME/state/delegate/` and existing `records.jsonl` stay in place. Older entries are grouped as `claude（旧）` (legacy Claude records), and skill audits fold the old name into `agent-lead`. Copy `skills/agent-lead/config.example.json` to `$RSTACK_HOME/config/agent-lead.json` if needed.
- **Legacy paths.** The tools no longer read `~/notes/retro`, `~/.local/state/agent-delegate`, `~/.local/share/agent-delegate/runs`, or `$AGENT_RETRO_DIR/config.json`. Move history to the corresponding new directories as needed. Rename `config.json` to `agent-retro.json` and move `runs/` to `state/delegate/runs/`.
- **`weekly-retro` → `agent-retro`.** Remove the old skill symlink and rerun `install.sh`. Move `$RSTACK_HOME/retro/` to `$RSTACK_HOME/agent-retro/`, rename `config/retro.json` to `config/agent-retro.json`, and replace `RETRO_DIR` and `RETRO_CONFIG` with `AGENT_RETRO_DIR` and `AGENT_RETRO_CONFIG`. Old-name retrospective sessions are still recognized and excluded.
- **`bot-retro` removed.** Rerun `install.sh` to clear old links into the repository. You can remove or archive the unused `$RSTACK_HOME/bot-retro/` and `config/bot-retro.json`.
- **`hooks/` removed.** If you previously ran `bash install.sh --hooks`, remove any entries pointing to this repository's deleted `hooks/pretool_guard.py` or `hooks/posttool_delegate_nudge.py` from `${GEMINI_HOME:-~/.gemini}/config/hooks.json` (and any Antigravity profile `hooks.json`), `${CLAUDE_CONFIG_DIR:-~/.claude}/settings.json`, and `${CODEX_HOME:-~/.codex}/hooks.json`, while keeping your other third-party hooks intact. You can remove `$RSTACK_HOME/state/hooks/` and `$RSTACK_HOME/config/guard_rules.json` if no longer needed.
