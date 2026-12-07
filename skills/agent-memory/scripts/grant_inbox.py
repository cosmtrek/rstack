#!/usr/bin/env -S python3 -I
"""Let sandboxed Codex sessions write memory notes by adding the inbox to its writable roots.

Usage: grant_inbox.py <inbox dir> [codex config.toml]
Only the inbox is granted; the memory tree itself stays read-only to agents.
The config is backed up before the first change and left alone when the entry already exists.
"""
import os
from pathlib import Path
import re
import shutil
import sys
import tomllib

TABLE = "sandbox_workspace_write"


def grant(text, inbox):
    """Return the new config text, or None when nothing needs to change."""
    data = tomllib.loads(text)
    table = data.get(TABLE)
    if table is None:
        block = f'[{TABLE}]\nwritable_roots = ["{inbox}"]\n'
        separator = "" if not text else ("\n" if text.endswith("\n") else "\n\n")
        return text + separator + block
    roots = table.get("writable_roots")
    if roots is not None and inbox in roots:
        return None
    header = re.search(rf"^\[{TABLE}\][ \t]*\n", text, re.M)
    if header is None:
        raise SystemExit(f"无法定位 [{TABLE}]（可能是内联表），请手动把 {inbox} 加入 writable_roots")
    if roots is None:
        return text[:header.end()] + f'writable_roots = ["{inbox}"]\n' + text[header.end():]
    line = re.compile(r"^(writable_roots[ \t]*=[ \t]*\[)(.*)\][ \t]*$", re.M)
    found = line.search(text, header.end())
    if found is None or "[" in found.group(2):
        raise SystemExit(f"writable_roots 不是单行数组，请手动把 {inbox} 加进去")
    inner = found.group(2).rstrip().rstrip(",")
    inner = (inner + ", " if inner.strip() else "") + f'"{inbox}"'
    return text[:found.start()] + found.group(1) + inner + "]" + text[found.end():]


def main():
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    inbox = str(Path(sys.argv[1]).expanduser().resolve())
    if '"' in inbox or "\\" in inbox:
        raise SystemExit("inbox 路径含引号或反斜杠，请手动配置")
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    config = Path(sys.argv[2]) if len(sys.argv) == 3 else codex_home / "config.toml"
    text = config.read_text() if config.exists() else ""
    updated = grant(text, inbox)
    if updated is None:
        print(f"Codex 已允许写入：{inbox}")
        return
    tomllib.loads(updated)  # never write a config Codex cannot parse
    if config.exists():
        backup = config.with_name(config.name + ".bak-agent-memory")
        if not backup.exists():
            shutil.copy2(config, backup)
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(updated)
    print(f"Codex 沙箱可写：{inbox}（{config}）")


if __name__ == "__main__":
    main()
