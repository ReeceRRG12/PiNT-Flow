"""One-way offline holds for tests and for a source checkout under investigation."""

import os
import sys
from pathlib import Path

NOTICE = (
    "Offline mode. Live tests, servers, pairing and iPerf3 are disabled. "
    "Use the in-memory simulation."
)


def _offline():
    if os.environ.get("PINT_FLOW_OFFLINE") == "1":
        return True
    # A local hold stays in the source checkout. It never travels inside a package.
    if getattr(sys, "frozen", False):
        return False
    return (Path(__file__).resolve().parents[1] / ".local" / "offline-only").is_file()


OFFLINE_NOTICE = NOTICE if _offline() else ""


def require_live():
    if OFFLINE_NOTICE:
        raise ValueError(OFFLINE_NOTICE)
