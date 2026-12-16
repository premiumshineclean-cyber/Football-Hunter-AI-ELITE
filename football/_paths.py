"""Locations shared by the toolkit, and a tiny import shim.

The tools can be run two ways:
    python -m tools.value_scanner ...        (from inside football/, as the README shows)
    from football.tools import value_scanner (from the app or the tests)

In the first case the project root is not on sys.path, so ``football_hunter`` (whose core maths the
tools reuse) would not import. ``ensure_project_on_path`` fixes that once, at import time.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

FOOTBALL_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = FOOTBALL_DIR.parent


def football_dir() -> Path:
    """Root of the toolkit; FOOTBALL_DIR overrides it (the app's API and the tests use this)."""
    env = os.getenv("FOOTBALL_DIR", "").strip()
    return Path(env) if env else FOOTBALL_DIR


def ensure_project_on_path() -> None:
    try:
        import football_hunter  # noqa: F401
    except ImportError:
        sys.path.insert(0, str(PROJECT_ROOT))
