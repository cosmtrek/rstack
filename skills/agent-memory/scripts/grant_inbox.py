#!/usr/bin/env -S python3 -I
"""Let Codex and agy use rstack-memory without per-call prompts.

Usage: grant_inbox.py <inbox dir> [codex config.toml]
       grant_inbox.py --agy <memory dir> [agy settings.json]
Codex gets the inbox as an extra sandbox writable root; agy gets allow rules for
`rstack-memory note` / `find` / `report` and read access to the memory dir. The memory tree itself
stays read-only to agents. Configs are backed up before the first change and left alone
when the entries already exist.
"""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import tomllib

TABLE = "sandbox_workspace_write"


def grant(text, inbox):
    """Return the new config text, or None when nothing needs to change."""
    data = tomllib.loads(text)
    table = data.get(TABLE)
    roots = []
    if table is None:
        block = f'[{TABLE}]\nwritable_roots = ["{inbox}"]\n'
        separator = "" if not text else ("\n" if text.endswith("\n") else "\n\n")
        updated = text + separator + block
    else:
        if not isinstance(table, dict) or not isinstance(table.get("writable_roots", []), list):
            raise SystemExit("writable_roots 配置无效，请手动配置")
        roots = table.get("writable_roots", [])
        if inbox in roots:
            return None
        header = re.search(rf"^\[{TABLE}\][ \t]*\n", text, re.M)
        if header is None:
            raise SystemExit(f"无法定位 [{TABLE}]（可能是内联表），请手动把 {inbox} 加入 writable_roots")
        if "writable_roots" not in table:
            updated = text[:header.end()] + f'writable_roots = ["{inbox}"]\n' + text[header.end():]
        else:
            next_table = re.compile(r"^[ \t]*\[", re.M).search(text, header.end())
            section_end = next_table.start() if next_table else len(text)
            line = re.compile(r"^(writable_roots[ \t]*=[ \t]*\[)(.*)\][ \t]*$", re.M)
            found = line.search(text, header.end(), section_end)
            if found is None or "[" in found.group(2):
                raise SystemExit(f"writable_roots 不是单行数组，请手动把 {inbox} 加进去")
            inner = found.group(2).rstrip().rstrip(",")
            inner = (inner + ", " if inner.strip() else "") + f'"{inbox}"'
            updated = text[:found.start()] + found.group(1) + inner + "]" + text[found.end():]
    try:
        new_data = tomllib.loads(updated)
    except tomllib.TOMLDecodeError:
        raise SystemExit("更新后 TOML 无效，请手动配置") from None
    if (new_data.get(TABLE) != {**(table or {}), "writable_roots": [*roots, inbox]}
            or {key: value for key, value in new_data.items() if key != TABLE}
            != {key: value for key, value in data.items() if key != TABLE}):
        raise SystemExit("更新未能保留原有 TOML 配置，请手动配置")
    return updated


def agy_rules(memory):
    return ["command(rstack-memory note)", "command(rstack-memory find)", "command(rstack-memory report)",
            f"read_file({memory})"]


def grant_agy(settings, memory):
    """Return updated agy settings, or None when every rule is already allowed."""
    permissions = settings.setdefault("permissions", {})
    allow = permissions.setdefault("allow", []) if isinstance(permissions, dict) else None
    if not isinstance(allow, list):
        raise SystemExit("agy settings.json 的 permissions.allow 不是列表，请手动配置")
    missing = [rule for rule in agy_rules(memory) if rule not in allow]
    if not missing:
        return None
    allow.extend(missing)
    return settings


def main_agy(args):
    memory = str(Path(args[0]).expanduser().resolve())
    gemini_home = Path(os.environ.get("GEMINI_HOME") or Path.home() / ".gemini")
    settings_file = Path(args[1]) if len(args) == 2 else gemini_home / "antigravity-cli" / "settings.json"
    if not settings_file.parent.is_dir():
        print("未发现 agy，跳过 agy 权限")
        return
    settings = json.loads(settings_file.read_text()) if settings_file.exists() else {}
    if not isinstance(settings, dict):
        raise SystemExit("agy settings.json 不是 JSON 对象，请手动配置")
    updated = grant_agy(settings, memory)
    if updated is None:
        print(f"agy 已放行 rstack-memory：{memory}")
        return
    if settings_file.exists():
        backup = settings_file.with_name(settings_file.name + ".bak-agent-memory")
        if not backup.exists():
            shutil.copy2(settings_file, backup)
    settings_file.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n")
    print(f"agy 放行 rstack-memory note/find/report 并可读：{memory}（{settings_file}）")


def main():
    if sys.argv[1:2] == ["--agy"]:
        if len(sys.argv) not in (3, 4):
            raise SystemExit(__doc__)
        main_agy(sys.argv[2:])
        return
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
    mode = 0o600
    if config.exists():
        mode = stat.S_IMODE(config.stat().st_mode)
        backup = config.with_name(config.name + ".bak-agent-memory")
        if not backup.exists():
            shutil.copy2(config, backup)
    config.parent.mkdir(parents=True, exist_ok=True)
    destination = config.resolve()
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                     prefix=".config-", delete=False) as temporary:
        temp_path = Path(temporary.name)
        try:
            temporary.write(updated)
            temporary.flush()
            os.fchmod(temporary.fileno(), mode)
            os.fsync(temporary.fileno())
            temporary.close()
            os.replace(temp_path, destination)
        finally:
            temp_path.unlink(missing_ok=True)
    print(f"Codex 沙箱可写：{inbox}（{config}）")


if __name__ == "__main__":
    main()
