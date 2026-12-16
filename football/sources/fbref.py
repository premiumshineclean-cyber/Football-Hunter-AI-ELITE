"""FBref: basic results (date, teams, score, and xG where the schedule table shows it).

FBref lost its advanced (Opta) stats in January 2026, so only the schedule table is read. Its
rules allow at most 10 requests per minute; this loader waits 6.5 s between requests.

Status (2026-12-11): FBref answers this machine with a Cloudflare challenge (HTTP 403), so the
live fetch raises ``SourceError``; the parser is tested against a saved sample table only. No
attempt is made to get around the challenge.
"""
from __future__ import annotations

from html.parser import HTMLParser

from . import _http as H
from .teams import team_key

BASE = "https://fbref.com/en/comps"
COMPS = {"E0": (9, "Premier-League"), "E1": (10, "Championship"), "SP1": (12, "La-Liga"),
         "SP2": (17, "Segunda-Division"), "I1": (11, "Serie-A"), "I2": (18, "Serie-B"),
         "D1": (20, "Bundesliga"), "F1": (13, "Ligue-1"), "F2": (60, "Ligue-2"),
         "N1": (23, "Eredivisie"), "P1": (32, "Primeira-Liga")}
FIELDS = ("date", "start_time", "home_team", "home_xg", "score", "away_xg", "away_team")
_cache = H.DiskCache("fbref")
_limiter = H.RateLimiter(6.5)


class _Schedule(HTMLParser):
    """Collects data-stat cells of rows in tables whose id starts with ``sched``."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self._in_table, self._row, self._stat, self._text = [], False, None, None, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table" and (a.get("id") or "").startswith("sched"):
            self._in_table = True
        elif self._in_table and tag == "tr":
            self._row = {}
        elif self._row is not None and tag in ("td", "th") and a.get("data-stat") in FIELDS:
            self._stat, self._text = a["data-stat"], []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._stat:
            self._row[self._stat] = " ".join("".join(self._text).split())
            self._stat = None
        elif tag == "tr" and self._row is not None:
            if self._row.get("home_team"):
                self.rows.append(self._row)
            self._row = None
        elif tag == "table":
            self._in_table = False

    def handle_data(self, data):
        if self._stat:
            self._text.append(data)


def _score(s: str) -> tuple[int | None, int | None]:
    parts = s.replace("–", "-").split("-")
    if len(parts) == 2 and all(p.strip().isdigit() for p in parts):
        return int(parts[0]), int(parts[1])
    return None, None


def _f(s: str | None) -> float | None:
    try:
        return float(s) if s else None
    except ValueError:
        return None


def parse_schedule(html: str | bytes) -> list[dict]:
    if isinstance(html, bytes):
        html = html.decode("utf-8", errors="replace")
    p = _Schedule()
    p.feed(html)
    out = []
    for r in p.rows:
        hg, ag = _score(r.get("score", ""))
        out.append({"date": r.get("date"), "time": r.get("start_time"), "home": r["home_team"],
                    "away": r.get("away_team"), "home_key": team_key(r["home_team"]),
                    "away_key": team_key(r.get("away_team", "")), "home_goals": hg, "away_goals": ag,
                    "home_xg": _f(r.get("home_xg")), "away_xg": _f(r.get("away_xg"))})
    return out


def schedule(league: str, start_year: int, opener=None) -> list[dict]:
    cid, name = COMPS[league]
    season = f"{start_year}-{start_year + 1}"
    url = f"{BASE}/{cid}/{season}/schedule/{season}-{name}-Scores-and-Fixtures"
    body, _ = H.fetch(url, cache=_cache, ttl=12 * 3600, limiter=_limiter, opener=opener, retries=0)
    return parse_schedule(body)
