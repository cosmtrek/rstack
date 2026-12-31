# Repository Maintenance

- Maintain nine bilingual introduction and design Markdown documents and eight SVGs across the two languages. Keep English at the original paths and Chinese in `docs/zh/`. Keep reciprocal language switches in the paired Markdown documents and point Chinese links to Chinese copies where available.
- Keep skill runtime files in English at their original paths, including `SKILL.md`, `references/`, `ledger/`, and `prompts/`. Keep personal language triggers and matching patterns in private configuration.
- Maintain diagram content for both languages in `docs/gen_diagrams.py`. Regenerate the eight SVGs with `python3 docs/gen_diagrams.py`.
- Preserve literal protocol values consumed by scripts, including Chinese dispatch modes, ledger levels, the ` 评估` schedule suffix, and `[待核实]`. Keep them intact in examples and English runtime instructions.
- Run these checks before committing:

  ```bash
  python3 -B scripts/check_docs_i18n.py
  bash scripts/check_public.sh --all
  python3 -IB -m unittest discover -s lib/tests
  python3 -IB -m unittest discover -s skills/agent-lead/tests
  python3 -IB -m unittest discover -s skills/agent-memory/tests
  python3 -IB -m unittest discover -s skills/agent-retro/tests
  ```
