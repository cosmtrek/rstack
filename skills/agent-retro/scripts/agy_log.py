"""Compatibility imports for the legacy Antigravity transcript helpers."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from lib.rstack_shared import sessions
from lib.rstack_shared.sessions import (
    EXIT, NON_RESULT, PATH_ARGS, STAMPS, TRANSCRIPTS, WRAPPERS,
    agy_command as command,
    agy_config_dirs as config_dirs,
    agy_conversations as conversations,
    agy_file_path as file_path,
    agy_result_error as result_error,
    agy_steps as steps,
    agy_user_text as user_text,
)


def brain_dirs(extra=()):
    return sessions.agy_brain_dirs(extra, include_t3=False)


def summaries(brain):
    """Return the legacy dict shape and zero fallback used by agent-lead."""
    return {
        cid: {'workspaces': list(summary.workspaces),
              'depth': summary.depth if summary.depth is not None else 0}
        for cid, summary in sessions.agy_summaries(brain).items()
    }


def ts(record):
    return sessions.parse_iso_ts(record.get('created_at'))
