# Repository Layout

English | [中文](zh/layout.md)

```text
README.md                    Project overview
LICENSE                      MIT license
.gitignore                   Private configuration and generated output exclusions
.github/workflows/check.yml  Documentation, public-content, unit, and syntax checks
lib/
  rstack_shared/             Shared path and session helpers
  tests/                     Shared library unit tests with synthetic fixtures
skills/
  agent-lead/
    SKILL.md                 Delegation criteria, cross-harness usage, and boundaries
    DESIGN.md                Rationale and cross-model routing design
    config.example.json      Private config template for Lead identity and per-stage Codex model and effort
    references/              Brief template, common and code-only envelopes, reviews, and reporting
    scripts/dispatch.sh      Assemble dispatches for recon, implementation, design/code review, and independent evaluation; log results
    scripts/dispatch_helper.py  Git-write conflict checks and model routing
    scripts/ledger.py        Core runtime ledger: auto / note / scored / list (delegates stats & efficiency to analytics.py)
    scripts/analytics.py     Delegation outcomes, dispatch efficiency, and retrospective summary
    tests/                   Unit tests
  agent-retro/
    SKILL.md                 Four steps to verify, triage, trace and confirm, then apply and archive
    DESIGN.md                Method and lessons learned
    config.example.json      Scan configuration for CLIs, workflows, skill directories, and aliases
    references/tune.md       On-demand checklist for the retrospective itself
    scripts/scan.py          Scan sessions and the delegation ledger into metrics, samples, and turns.tsv
    scripts/skill_stats.py   Skill inventory, session usage, and three objective sentinels
    scripts/turn.py          Inspect the trace around a selected user message
    scripts/agy_log.py       Compatibility wrapper forwarding to lib/rstack_shared/sessions.py
    scripts/replay.py        Targeted live-workspace replays and model judging
    scripts/rstack_paths.py  Compatibility wrapper forwarding to lib/rstack_shared/paths.py
    replays/README.md        Replay format and workflow
    replays/examples/        Example replay tasks
    ledger/                  Ledger and change record templates
    tests/                   Unit tests with synthetic session fixtures
  agent-memory/
    SKILL.md                 Lookup, notes, and maintenance
    DESIGN.md                Incremental distillation, consolidation, credential filtering, and atomic publishing
    scripts/                 Session reading, distillation, consolidation, publishing, and rstack-memory
    prompts/                 Distill and consolidate protocols plus shared rules in types.md
    systemd/                 Daily service and timer
    tests/                   Unit tests
    config.example.json      Private configuration template
global/
  AGENTS.example.md          Shared instructions for the three skills
docs/
  setup.md, layout.md        Installation, configuration, and repository layout
  gen_diagrams.py            Architecture diagram generator
  *.svg                      English diagrams
  zh/
    README.md, setup.md, layout.md
    global/AGENTS.example.md
    *.svg                    Chinese diagrams
    skills/                  Chinese copies of skill designs and the replay README
scripts/
  check_public.sh            Pre-commit public-content check
  check_docs_i18n.py         Read-only bilingual documentation checks
AGENTS.md                    Repository documentation maintenance and verification
install.sh                   Link skills for Claude Code, Codex, and agy, clean old links,
                             initialize $RSTACK_HOME, and install the pre-commit hook
```

## Maintaining Both Languages

- Maintain eight bilingual Markdown pairs and eight SVGs across the two languages. Keep English at the original paths and Chinese under [docs/zh/](zh/README.md). Put reciprocal language links under the title of each paired Markdown document.
- Keep skill runtime files in English at their original paths, including `SKILL.md`, `references/`, `ledger/`, and `prompts/`. Chinese documents link to Chinese copies where available and to the original paths for English-only files and scripts.
- Edit both languages in [gen_diagrams.py](gen_diagrams.py) and run `python3 docs/gen_diagrams.py` to regenerate both sets of SVGs.
