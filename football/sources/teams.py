"""Team-name normalisation shared by every loader.

Reuses mo's curated cross-source identity (``football_hunter.data.teams``: accent folding,
generic-token removal, alias table; never fuzzy-merges a single name) instead of keeping a
second copy here. ``team_key`` is the join key between sources.
"""
from __future__ import annotations

from football_hunter.data.teams import canonical_key, same_team  # noqa: F401


def team_key(name: str) -> str:
    return canonical_key(name) if isinstance(name, str) else ""


# ---- registry: the clubs this project knows -------------------------------------------------
# football/sources/team_registry.csv lists every club key seen in the football-data.co.uk files
# (the main source), with its spellings and leagues. Any name from any source whose key is not in
# it is "unmapped": either a new club (regenerate the registry) or a spelling missing from the
# alias table in football_hunter/data/teams.py (add it there).
import csv  # noqa: E402
from functools import lru_cache  # noqa: E402
from pathlib import Path  # noqa: E402

REGISTRY = Path(__file__).with_name("team_registry.csv")


@lru_cache(maxsize=1)
def registry_keys() -> frozenset[str]:
    with REGISTRY.open(newline="") as f:
        return frozenset(r["key"] for r in csv.DictReader(f))


def unmapped(names) -> list[str]:
    """Names whose key is not a known club, sorted and de-duplicated."""
    known = registry_keys()
    return sorted({n for n in names if isinstance(n, str) and team_key(n) not in known})


def write_registry(matches) -> int:
    """Rebuild the registry from standardised football-data.co.uk matches; returns the club count."""
    rows: dict[str, dict] = {}
    for side in ("home", "away"):
        for name, league in zip(matches[side], matches["league"]):
            r = rows.setdefault(team_key(name), {"names": set(), "leagues": set()})
            r["names"].add(name)
            r["leagues"].add(league)
    with REGISTRY.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["key", "names", "leagues"])
        for k in sorted(rows):
            w.writerow([k, "|".join(sorted(rows[k]["names"])), "|".join(sorted(rows[k]["leagues"]))])
    registry_keys.cache_clear()
    return len(rows)
