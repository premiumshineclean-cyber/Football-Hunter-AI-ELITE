"""Understat: match xG for the top five leagues (EPL, La Liga, Bundesliga, Serie A, Ligue 1).

League pages (``https://understat.com/league/<League>/<start year>``) have embedded the season's
matches as ``var datesData = JSON.parse('<\\x-escaped JSON>')``. The parser also accepts the same
match list as plain JSON (a list, or an object with a ``dates`` key).

Status (2026-12-11): from this machine every Understat URL returns its error page, so the live
fetch raises ``SourceError``; the parser is tested against a saved sample in that format only.
One request per 3 s; a finished season is cached forever, the current one for 12 h.
"""
from __future__ import annotations

import json
import re
from datetime import date

from . import _http as H
from .teams import team_key

BASE = "https://understat.com"
LEAGUES = {"E0": "EPL", "SP1": "La_liga", "D1": "Bundesliga", "I1": "Serie_A", "F1": "Ligue_1"}
_DATES = re.compile(r"datesData\s*=\s*JSON\.parse\('(?P<data>(?:[^'\\]|\\.)*)'\)")
_cache = H.DiskCache("understat")
_limiter = H.RateLimiter(3.0)


def _unescape(s: str) -> str:
    # \xNN escapes are UTF-8 bytes: undo the JS escaping, then decode the bytes as UTF-8.
    return s.encode("utf-8").decode("unicode_escape").encode("latin-1").decode("utf-8", errors="replace")


def parse_matches(raw) -> list[dict]:
    """Finished matches with xG from a league page (str/bytes) or its JSON (list/dict)."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        m = _DATES.search(raw)
        if m:
            items = json.loads(_unescape(m.group("data")))
        else:
            try:
                items = json.loads(raw)
            except ValueError as e:
                raise H.SourceError("understat: no match data on the page (blocked or format changed)") from e
    else:
        items = raw
    if isinstance(items, dict):
        items = items.get("dates", [])
    out = []
    for it in items:
        if not it.get("isResult"):
            continue
        h, a = it["h"]["title"], it["a"]["title"]
        out.append({"id": it["id"], "datetime": it["datetime"], "home": h, "away": a,
                    "home_key": team_key(h), "away_key": team_key(a),
                    "home_goals": int(it["goals"]["h"]), "away_goals": int(it["goals"]["a"]),
                    "home_xg": float(it["xG"]["h"]), "away_xg": float(it["xG"]["a"])})
    return out


def league_matches(league: str, start_year: int, opener=None, today: date | None = None) -> list[dict]:
    finished = (today or date.today()) >= date(start_year + 1, 8, 1)
    body, _ = H.fetch(f"{BASE}/league/{LEAGUES[league]}/{start_year}", cache=_cache,
                      ttl=None if finished else 12 * 3600, limiter=_limiter, opener=opener)
    return parse_matches(body)
