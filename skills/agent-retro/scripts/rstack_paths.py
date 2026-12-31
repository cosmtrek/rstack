"""Compatibility imports for the legacy agent-retro path helpers."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from lib.rstack_shared import paths
from lib.rstack_shared.paths import git_root, is_rstack_repo, refuse_repo_out

__all__ = ['RSTACK_HOME', 'AGENT_RETRO_DIR', 'CONFIG_DIR', 'STATE_DIR',
           'git_root', 'is_rstack_repo', 'refuse_repo_out']


def __getattr__(name):
    resolver = {
        'RSTACK_HOME': paths.rstack_home,
        'AGENT_RETRO_DIR': paths.retro_dir,
        'CONFIG_DIR': paths.config_dir,
        'STATE_DIR': paths.state_dir,
    }.get(name)
    if resolver is None:
        raise AttributeError(name)
    return str(resolver())
