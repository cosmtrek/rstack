#!/usr/bin/env python3
"""Compatibility entry point for the offline dispatch timing report."""

from pathlib import Path
import sys

scripts = str(Path(__file__).resolve().parent)
if scripts not in sys.path:
    sys.path.insert(0, scripts)

__all__ = ["analyze", "iter_main_sessions", "outcome", "main"]


def __getattr__(name):
    import analytics
    if name == "_iso_ts":
        return analytics.sessions.parse_iso_ts
    return getattr(analytics, name)


if __name__ == "__main__":
    from analytics import main
    main()
