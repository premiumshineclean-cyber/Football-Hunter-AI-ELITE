"""Public football data loaders for research (pandas tables)."""

import sys
from pathlib import Path

try:
    from football_hunter import core as _core  # noqa: F401
except ImportError:  # run as `python -m sources.x` from inside football/
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
