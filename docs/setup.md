# Installation and Configuration

English | [中文](zh/setup.md)

## What install.sh Does

- **Links skills.** Installs `agent-lead`, `agent-retro`, and `agent-memory` in agy's `~/.gemini/config/skills`, Codex's `~/.codex/skills`, and Claude Code's `~/.claude/skills`. It skips existing skills with the same names. It honors `GEMINI_HOME`, `CODEX_HOME`, and `CLAUDE_CONFIG_DIR`. Set `AGY_SKILL_DIR`, `CODEX_SKILL_DIR`, or `CLAUDE_SKILL_DIR` to override a destination, or set it to an empty string to skip that harness's links. Empty `AGY_SKILL_DIR` and `CODEX_SKILL_DIR` also skip that harness's memory permission changes.
- **Removes obsolete symlinks.** Removes links for deleted or renamed skills, such as `bot-retro` and `claude-lead`, when they point into this repository.
- **Initializes private storage.** Creates `$RSTACK_HOME` (default `~/.rstack`) with mode 700. See [Public and Private Data](#public-and-private-data).
- **Installs a public-content check.** Adds a Git pre-commit hook to this repository. Reports and leaves an existing third-party hook in place.
- **With `--hooks`**, merges the guard and delegation nudge hooks into Antigravity's `hooks.json` and Claude Code's `settings.json`, and merges the `PreToolUse` command guard into Codex's `${CODEX_HOME:-~/.codex}/hooks.json` when that file exists, backing up existing settings before changing them. The skill-directory variables do not control hooks. Use `python3 hooks/install_hooks.py --agy`, `--claude`, or `--codex` to select one host, and `AGY_CONFIG_DIRS` to set the Antigravity hook configuration directories.
- See [agent-memory](#agent-memory) for memory permissions.

Scanning and delegation use built-in defaults. To customize model routing or rules, copy the relevant `*.example.*` file to `$RSTACK_HOME/config/` and edit it there.

## Language Support

English and Chinese documentation is available. Skill instructions are maintained in English. Some CLI arguments, ledger enums, internal markers, and diagnostics use Chinese literals. Preserve documented protocol values verbatim.

The built-in `scan.py` patterns for user interventions and assistant self-corrections primarily match Chinese. Before running `/agent-retro` on English sessions, copy [the example config](../skills/agent-retro/config.example.json) to `$RSTACK_HOME/config/agent-retro.json` and adapt its English patterns to reduce undercounting of user interventions. Assistant self-correction detection still uses the built-in pattern.

## Environment Variables

| Variable | Purpose | Default |
|---|---|---|
| `AGENT_LEAD_CONFIG` | agent-lead config with Lead references and per-stage CLI, model, and effort | `$RSTACK_HOME/config/agent-lead.json` |
| `CLI` / `MODEL` / `EFFORT` / `SERVICE_TIER` | Per-dispatch backend (`agy`/`codex`/`claude`), model, reasoning effort, and Codex service tier | `agent-lead.json` or built-in defaults |
| `LEAD_CLI` / `LEAD_MODEL` | Override the Lead harness and model for logging and cross-model review | Detected from the session, falling back to `agent-lead.json` |
| `TIMEOUT` | Dispatch timeout in seconds | Configured `timeout` or 1800 |
| `DELEGATE_WRITABLE` | Additional writable directories for delegation (also configurable via `writable_dirs`) | None |
| `NUDGE_THRESHOLD` | Consecutive read-only calls before a nudge. Escalation starts at twice this threshold | 25 |
| `RSTACK_HOME` | Private root for config, retrospectives, and logs | `~/.rstack` |
| `RSTACK_RULES` | Guard rules file | `$RSTACK_HOME/config/guard_rules.json`, or built-in examples |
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
| `agent-lead` execution via `dispatch.sh` | Stateless, read-only recon, design review, code review, and independent evaluation | All stages, including sandboxed implementation and `RESUME` | Stateless, read-only recon, design review, code review, and independent evaluation |
| `agent-retro` skill | Installed at `~/.gemini/config/skills` | Yes | Yes |
| `agent-memory` skill and `rstack-memory` | `settings.json` permits `note`/`find`/`report` and memory reads | Inbox added to `writable_roots` | Yes |
| Global instructions (link to a common file manually) | `~/.gemini/GEMINI.md` | `~/.codex/AGENTS.md` | `~/.claude/CLAUDE.md` |
| Nightly memory scan | Excludes subagents and defers sessions with unknown depth | Yes | Yes |
| Session reads by `scan.py`, `turn.py`, `ledger.py`, and `timing.py` | `ag:` (excludes delegated runs and subagents with `nesting_depth > 0`) | `cx:` (separates interactive and headless runs) | `cl:` |
| `replay.py` | Yes | Yes | Yes |
| Guard and delegation nudge hooks | `run_command` guard, `PostToolUse` counting, and `PreInvocation` nudges | `PreToolUse` `Bash` guard via `hooks.json`; shared read-only classification for `timing.py` and `scan.py` | Run live |

Code review uses `REVIEW_BASE=<ref>` and defaults to Codex `astra` at high effort. Design review and independent evaluation use agy `gemini-4-carbon-medium` by default, or Codex `astra` at high effort when the Lead is agy.

Codex executes replays from all three harnesses. For design and code review, Codex enforces a read-only sandbox with approvals disabled. Codex recon and independent evaluation (`STAGE=评估`) use a `workspace-write` sandbox to save artifacts in the assigned run directory. The task keeps repository files read-only. Antigravity handles read-only tasks through its default automatic approval flow and a post-run workspace comparison. Claude Code disables editing tools and refuses permission prompts for these tasks.

Default model choices depend on the installed CLIs and the models available to the signed-in accounts. On a Codex-only installation, copy `skills/agent-lead/config.example.json` to `$RSTACK_HOME/config/agent-lead.json` and set the `cli` for both `stages.design` and `stages.eval` and their `alt_when_same_cli_as_lead` routes to `codex`. Choose available models and check that the routed model family differs from the Lead’s.

agy sessions come from `<brain>/<conversationId>/.system_generated/logs/transcript_full.jsonl`, with `transcript.jsonl` as a fallback. The scanner reads workspace and nesting metadata from the read-only `conversation_summaries.db` one level above the brain. Without it, scanning continues, workspace coverage is unavailable, and subagents are included.

The default is `${GEMINI_HOME:-~/.gemini}/*/brain`. Add other locations, such as those used by T3 Code, through `AGY_BRAIN_DIRS` or `agy_brain_dirs` in private `agent-lead.json` or `agent-retro.json`. `ledger.py` and `timing.py` already include `~/.t3/userdata/providers/antigravity/*/antigravity-acp/brain`.

## agent-memory

- The installer links `rstack-memory` into `~/.local/bin` and creates `$RSTACK_HOME/memory/inbox/`.
- It backs up Codex's `config.toml` and adds the inbox to global `writable_roots`. If the Antigravity CLI configuration directory exists, it backs up existing `settings.json` and updates it to allow `rstack-memory note`, `find`, `report`, and memory reads. These permissions let Codex and agy search memory, leave notes, and report drift. Interactive agents normally write only to the inbox. The managed `rstack-memory` workflow updates published memory through the timer or maintainer-run `run`, `review`, `revert`, and `rescan` commands. See [global/AGENTS.example.md](../global/AGENTS.example.md) for shared instructions.
- `--memory-timer` installs a user systemd timer for 03:30 daily. The first install writes a PATH that includes Node to `${XDG_CONFIG_HOME:-~/.config}/rstack/memory.env` so the service can find Codex installed via fnm or nvm. Enable and inspect it on Linux after installation.

  ```bash
  systemctl --user daemon-reload
  systemctl --user enable --now rstack-memory.timer
  systemctl --user list-timers rstack-memory.timer
  journalctl --user -u rstack-memory.service
  ```

  On macOS or other hosts without systemd, schedule `rstack-memory run` yourself with launchd or cron. If you customize `XDG_CONFIG_HOME` or `RSTACK_HOME`, align the service's `EnvironmentFile` and `RSTACK_HOME` with your installation. The shipped service reads `%h/.config/rstack/memory.env`.
- Copy `skills/agent-memory/config.example.json` to `$RSTACK_HOME/config/agent-memory.json` to customize models, budgets, review quotas and cooldown, session sources, exclusions, and aliases. Put a `.no-memory` file in an evaluation or temporary directory to skip scanning it.
- Common commands (prefix with `rstack-memory`):
  - `find [--here | --topic <project>] [--global] <words…>` searches entries.
  - `note <content>` leaves a note, and `report <entry> --reason <reason> [--evidence <evidence>]` reports drift.
  - `run --dry-run` and `review --dry-run` preview changes. `run --no-review` runs the increment alone, and `review [--topic <project>] [--force]` runs a manual review.
  - `status` shows state, `revert <batch|entry>` withdraws a batch or entry, and `rescan <batch>` rereads sessions with unpublished entries in the batch.
  - `run --since <start> --until <date>` replays history in order.

## Public and Private Data

This public repository holds general mechanisms and fixes. Keep environment-specific material under `$RSTACK_HOME`.

```text
$RSTACK_HOME/
  config/
    agent-lead.json     Lead models, per-stage cli/model/effort, cross-model review routing, writable_dirs
    agent-retro.json    scan.py settings: CLIs, workflow categories, ID forms, intervention phrases, agy_brain_dirs, skill_dirs and skill_aliases
    agent-memory.json   Memory models, budgets, session sources, aliases
    guard_rules.json    Replaces the built-in guard rules. See hooks/guard_rules.example.json
    envelope.local.md   Local constraints appended to references/envelope.md
    denylist.txt        Extra terms for check_public.sh (project names, internal domains, etc.), one per line
  agent-retro/          Retrospective results: <year>-W<week>/, metrics.jsonl, ledger/, replays/
  memory/               Shared memory Git repository and inbox/
  state/
    delegate/           agent-lead ledger records.jsonl and run artifacts in runs/
    hooks/              Hook matches in hits.jsonl and nudge counters in nudge/
```

- **Choose where changes belong.** Keep local rules, model preferences, regular expressions, and examples in `$RSTACK_HOME`. Put portable mechanism improvements and fixes in the repository.
- **Run the pre-commit scan.** `bash scripts/check_public.sh` scans staged files. Use `--all` or pass filenames to expand the scope. It checks paths, IPs, emails, UUIDs, long hex strings, common key prefixes, current user and host names, denylist terms, and private filenames. Mark confirmed false positives with `check-public:ignore`.
- **Keep generated data out of the checkout.** `scan.py` and `replay.py` reject output paths in the repository. `.gitignore` also excludes retrospective output and `*.local.*`.
- **Keep local records private.** Scanning reads Antigravity (agy), Codex, and Claude Code sessions from all local projects. Reports may contain original messages, commands, paths, and environment identifiers. Models used for retrospectives, replays, and judging see the relevant samples, prompts, and answers. Hook logs store statistics only.
- **Nightly memory and previews use model calls.** When eligible work reaches a model stage, the nightly run and `run --dry-run` or `review --dry-run` send selected session excerpts, notes, memory content, or review evidence through the configured Codex CLI and consume provider tokens. Memory applies pattern-based credential filtering before sending payloads. It can miss secrets and other sensitive content. Use `.no-memory` or configured exclusions for sessions whose content should stay local. The memory filter covers memory processing. Delegation and retrospective replay have their own input paths.
- **Use the shipped templates.** The repository's `ledger/` and `replays/examples/` are templates. Store your records in `$RSTACK_HOME/agent-retro`.

## Upgrading from Older Versions

- **`claude-lead` → `agent-lead`.** Run `bash install.sh` again to remove old links into this repository and link `agent-lead` into all three harnesses. `$RSTACK_HOME/state/delegate/` and existing `records.jsonl` stay in place. Older entries are grouped as `claude（旧）` (legacy Claude records), and skill audits fold the old name into `agent-lead`. Copy `skills/agent-lead/config.example.json` to `$RSTACK_HOME/config/agent-lead.json` if needed.
- **Legacy paths.** The tools no longer read `~/notes/retro`, `~/.local/state/agent-delegate`, `~/.local/share/agent-delegate/runs`, `~/.local/state/agent-hooks`, or `$AGENT_RETRO_DIR/config.json`. Move history to the corresponding new directories as needed. Rename `config.json` to `agent-retro.json` and move `runs/` to `state/delegate/runs/`.
- **`weekly-retro` → `agent-retro`.** Remove the old skill symlink and rerun `install.sh`. Move `$RSTACK_HOME/retro/` to `$RSTACK_HOME/agent-retro/`, rename `config/retro.json` to `config/agent-retro.json`, and replace `RETRO_DIR` and `RETRO_CONFIG` with `AGENT_RETRO_DIR` and `AGENT_RETRO_CONFIG`. Old-name retrospective sessions are still recognized and excluded.
- **`bot-retro` removed.** Rerun `install.sh` to clear old links into the repository. You can remove or archive the unused `$RSTACK_HOME/bot-retro/` and `config/bot-retro.json`.
