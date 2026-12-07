"""Shared paths, private I/O, and repository inspection."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
RETRO = SKILL.parent / "agent-retro" / "scripts"
MARKER = "[RSTACK AGENT MEMORY INTERNAL v1]"


class MemoryError(Exception):
    """An error whose message is safe to display."""


def load_sibling(name):
    spec = importlib.util.spec_from_file_location(name, RETRO / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def private_path(home, path):
    resolved = path.resolve()
    try:
        load_sibling("rstack_paths").refuse_repo_out(resolved, "$RSTACK_HOME/memory")
    except SystemExit:
        raise MemoryError("拒绝写入：记忆输出目录在 rstack 仓库内") from None
    if resolved != home and home not in resolved.parents:
        raise MemoryError("输出路径离开了私有根目录")
    if path != resolved:
        raise MemoryError("私有输出路径不得经过软链")
    return resolved


def atomic_write(path, data, *, prefix=".write-"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=prefix, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(data.encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
            file.close()
            os.replace(temp, path)
            sync_dir(path.parent)
        finally:
            if temp.exists():
                temp.unlink()


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def jsonl(values):
    return "".join(dump(value) + "\n" for value in values)


def git_env():
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def inspect_git(path, *args):
    try:
        result = subprocess.run(
            ["git", "-C", str(path), *args], capture_output=True, text=True,
            stdin=subprocess.DEVNULL, env=git_env(), timeout=5,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""
