#!/usr/bin/env python3
"""把本仓库的 hook 幂等地合并到 Claude Code（settings.json）、Codex（hooks.json）与 Antigravity（hooks.json）。改动前先备份。"""
import glob
import json
import os
import shlex
import shutil
import sys
import tempfile
import time
from pathlib import Path


def install(groups, script, matcher=None):
    command = f"python3 -I {shlex.quote(str(script))}"
    updated = []
    for group in groups:
        existing = group.get("hooks", [])
        kept = []
        for hook in existing:
            old = hook.get("command", "")
            # 仅识别历史安装器生成的直接调用，也接受旧版没有引号的路径。
            path = old.removeprefix("python3 -I ").strip("'\"")
            if (old.startswith("python3 -I ") and Path(path).is_absolute()
                    and Path(path).name == script.name
                    and old not in (command, f"python3 -I {script}")):
                continue
            if old == f"python3 -I {script}" and old != command:
                hook = dict(hook, command=command)
            kept.append(hook)
        if kept or not existing:
            updated.append(dict(group, hooks=kept) if kept != existing else group)
    if not any(group.get("matcher") == matcher and any(h.get("command") == command for h in group.get("hooks", []))
               for group in updated):
        entry = {"hooks": [{"type": "command", "command": command, "timeout": 5}]}
        if matcher is not None:
            entry["matcher"] = matcher
        updated.append(entry)
    return updated


def atomic_write_json(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        stamp = time.strftime("%Y%m%d%H%M%S")
        with tempfile.NamedTemporaryFile(prefix=f"{path.name}.bak-{stamp}-", dir=path.parent, delete=False) as backup:
            shutil.copyfile(path, backup.name)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def install_claude(directory: Path):
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser()
    path = (config / "settings.json").resolve()
    settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    before = json.dumps(settings, sort_keys=True)
    hooks = settings.setdefault("hooks", {})
    hooks["PreToolUse"] = install(hooks.get("PreToolUse", []), directory / "pretool_guard.py", matcher="Bash")
    hooks["PostToolUse"] = install(hooks.get("PostToolUse", []), directory / "posttool_delegate_nudge.py")
    if json.dumps(settings, sort_keys=True) == before:
        print(f"Claude Hook 已安装：{path}")
        return
    atomic_write_json(path, settings)
    print(f"已更新 Claude Hook：{path}")


def install_codex(directory: Path):
    """Codex 也执行 PreToolUse(Bash) hook，格式与 Claude 相同：同一份守卫合并进 ~/.codex/hooks.json。"""
    target = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser() / "hooks.json"
    if not target.exists():
        print(f"未找到 Codex hooks.json，跳过 Codex Hook：{target}")
        return
    path = target.resolve() if target.is_symlink() else target
    data = json.loads(path.read_text(encoding="utf-8"))
    before = json.dumps(data, sort_keys=True)
    hooks = data.setdefault("hooks", {})
    hooks["PreToolUse"] = install(hooks.get("PreToolUse", []), directory / "pretool_guard.py", matcher="Bash")
    if json.dumps(data, sort_keys=True) == before:
        print(f"Codex Hook 已安装：{path}")
        return
    atomic_write_json(path, data)
    print(f"已更新 Codex Hook：{path}")


def agy_hook_targets():
    env_dirs = os.environ.get("AGY_CONFIG_DIRS")
    if env_dirs:
        return [Path(os.path.expanduser(d)) / "hooks.json" for d in env_dirs.split(os.pathsep) if d.strip()]
    targets = []
    candidates = [Path("~/.gemini").expanduser() / "config"]
    if os.environ.get("GEMINI_HOME"):
        candidates.append(Path(os.environ["GEMINI_HOME"]).expanduser() / "config")
    for p in sorted(glob.glob(os.path.expanduser("~/.t3/userdata/providers/antigravity/*/config"))):
        candidates.append(Path(p))
    for d in candidates:
        if d.is_dir():
            targets.append(d / "hooks.json")
    seen, out = set(), []
    for t in targets:
        rp = t.resolve()
        if rp not in seen:
            seen.add(rp)
            out.append(t)
    return out


def install_agy(directory: Path):
    guard_cmd = f"python3 -I {shlex.quote(str(directory / 'pretool_guard.py'))}"
    nudge_cmd = f"python3 -I {shlex.quote(str(directory / 'posttool_delegate_nudge.py'))}"
    desired = {
        "rstack-guard": {
            "PreToolUse": [
                {
                    "matcher": "run_command",
                    "hooks": [{"type": "command", "command": guard_cmd, "timeout": 5}],
                }
            ]
        },
        "rstack-delegate-nudge": {
            "PostToolUse": [
                {
                    "matcher": "*",
                    "hooks": [{"type": "command", "command": nudge_cmd, "timeout": 5}],
                }
            ],
            "PreInvocation": [
                {"type": "command", "command": nudge_cmd, "timeout": 5}
            ],
        },
    }
    targets = agy_hook_targets()
    if not targets:
        print("未找到 Antigravity 配置目录，跳过 agy Hook。")
        return
    for target in targets:
        path = target.resolve() if target.is_symlink() else target
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        before = json.dumps(data, sort_keys=True)
        for k, v in desired.items():
            data[k] = v
        if json.dumps(data, sort_keys=True) == before:
            print(f"Antigravity Hook 已安装：{path}")
            continue
        atomic_write_json(path, data)
        print(f"已更新 Antigravity Hook：{path}")


def main():
    os.umask(0o077)
    args = set(sys.argv[1:])
    directory = Path(__file__).resolve().parent
    all_hosts = not (args & {"--claude", "--codex", "--agy"})
    if all_hosts or "--claude" in args:
        install_claude(directory)
    if all_hosts or "--codex" in args:
        install_codex(directory)
    if all_hosts or "--agy" in args:
        install_agy(directory)


if __name__ == "__main__":
    main()
