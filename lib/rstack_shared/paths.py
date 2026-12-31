"""Resolve rstack paths on demand and guard private outputs from public repositories."""

import json
import os
from pathlib import Path
import re
import subprocess


_REMOTE = re.compile(rb"[/:]rstack(?:\.git)?/?$")


def rstack_home() -> Path:
    return Path(os.path.expanduser(os.environ.get("RSTACK_HOME") or "~/.rstack"))


def config_dir() -> Path:
    return rstack_home() / "config"


def state_dir() -> Path:
    return rstack_home() / "state"


def retro_dir() -> Path:
    return Path(os.path.expanduser(os.environ.get("AGENT_RETRO_DIR") or str(rstack_home() / "agent-retro")))


def t3_userdata_dir(override: str | None = None) -> tuple[Path, bool]:
    """Return the resolved userdata path and whether it was explicitly selected."""
    selected = override or os.environ.get("T3_USERDATA")
    value = selected or os.path.join(os.environ.get("T3CODE_HOME") or "~/.t3", "userdata")
    expanded = Path(os.path.expandvars(value)).expanduser()
    try:
        resolved = expanded.resolve()
    except OSError:
        resolved = Path(os.path.normpath(expanded))
    return resolved, bool(selected)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def git_root(path: str | Path) -> str | None:
    """Find an enclosing Git checkout, including linked worktrees."""
    current = Path(os.path.realpath(path))
    for parent in (current, *current.parents):
        if (parent / ".git").exists():
            return str(parent)
    return None


def is_rstack_repo(root: str | Path) -> bool:
    root = Path(os.path.realpath(root))
    if str(root) == git_root(repo_root()):
        return True
    skills = root / "skills"
    if (skills / "agent-retro/scripts/scan.py").is_file() and (
        (skills / "agent-lead").is_dir() or (skills / "claude-lead").is_dir()
    ):
        return True
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "config", "--get-regexp", r"^remote\..*\.url$"],
            capture_output=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return any(_REMOTE.search(line.split(None, 1)[-1].strip()) for line in result.stdout.splitlines() if line.strip())


def refuse_repo_out(path: str | Path, default_dir: str = "$RSTACK_HOME/agent-retro") -> None:
    """Exit with the existing installer diagnostic for an output inside rstack."""
    root = git_root(path)
    if root and is_rstack_repo(root):
        raise SystemExit(
            f"拒绝写入：输出目录 {os.path.realpath(path)} 在 rstack 仓库（{root}）里。复盘产物含会话原文和环境标识，"
            f"只能写私有目录。去掉 --out 用默认的 {default_dir}，或指定仓库外的目录。"
        )


def load_json_config(path: str | Path, *, strict: bool = False) -> dict:
    """Read a JSON object. Missing files return an empty dict in either mode."""
    try:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        if strict:
            raise ValueError(f"Cannot read JSON configuration at {path}") from error
        return {}
    if isinstance(config, dict):
        return config
    if strict:
        raise ValueError(f"Expected a JSON object at {path}")
    return {}


def latest_codex_model(family_or_name: str, codex_home: str | Path | None = None) -> str:
    """Resolve an exact cached slug or the latest visible family slug, or return empty."""
    if not family_or_name:
        return ""
    cache = Path(codex_home or os.environ.get("CODEX_HOME") or "~/.codex").expanduser() / "models_cache.json"
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    models = data.get("models") if isinstance(data, dict) else data
    if not isinstance(models, list):
        return ""
    pattern = re.compile(rf"gpt-([0-9]+(?:\.[0-9]+)*)-{re.escape(family_or_name)}")
    versions = []
    for model in models:
        slug = model.get("slug") if isinstance(model, dict) else None
        if not isinstance(slug, str) or model.get("visibility", "list") != "list":
            continue
        if slug == family_or_name:
            return slug
        match = pattern.fullmatch(slug)
        if match:
            versions.append((tuple(map(int, match[1].split("."))), slug))
    return max(versions)[1] if versions else ""
