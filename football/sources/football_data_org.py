"""football-data.org v4: fixtures/results and standings.

Free tier: 10 requests per minute (enforced here as one request per 6.5 s) and a limited set of
competitions (PL, ELC, PD, SA, BL1, FL1, DED, PPL among the leagues used here). Key:
``FOOTBALL_DATA_API_KEY`` in .env (header ``X-Auth-Token``; never cached or logged).

Docs: https://www.football-data.org/documentation/quickstart
"""
from __future__ import annotations

import json
import urllib.parse

from . import _http as H
from .teams import team_key

BASE = "https://api.football-data.org/v4"
COMPETITIONS = {  # football-data.co.uk code -> football-data.org code (free tier only)
    "E0": "PL", "E1": "ELC", "SP1": "PD", "I1": "SA", "D1": "BL1", "F1": "FL1", "N1": "DED", "P1": "PPL",
}
_cache = H.DiskCache("football_data_org")
_limiter = H.RateLimiter(6.5)


def _get(path: str, params: dict, ttl: float, opener=None) -> dict:
    url = f"{BASE}/{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
    key = H.api_key("FOOTBALL_DATA_API_KEY") if opener is None else "test-key"
    body, _ = H.fetch(url, cache=_cache, ttl=ttl, limiter=_limiter, headers={"X-Auth-Token": key},
                      opener=opener)
    return json.loads(body)


def parse_matches(data: dict) -> list[dict]:
    out = []
    for m in data.get("matches", []):
        ft = (m.get("score") or {}).get("fullTime") or {}
        h, a = m["homeTeam"]["name"], m["awayTeam"]["name"]
        out.append({"id": m["id"], "utc_date": m["utcDate"], "status": m["status"],
                    "matchday": m.get("matchday"), "home": h, "away": a,
                    "home_key": team_key(h), "away_key": team_key(a),
                    "home_goals": ft.get("home"), "away_goals": ft.get("away")})
    return out


def parse_standings(data: dict) -> list[dict]:
    total = next((s for s in data.get("standings", []) if s.get("type") == "TOTAL"), None)
    if not total:
        return []
    return [{"position": r["position"], "team": r["team"]["name"], "team_key": team_key(r["team"]["name"]),
             "played": r["playedGames"], "won": r["won"], "draw": r["draw"], "lost": r["lost"],
             "points": r["points"], "goals_for": r["goalsFor"], "goals_against": r["goalsAgainst"]}
            for r in total.get("table", [])]


def matches(league: str, season: int | None = None, status: str | None = None, opener=None) -> list[dict]:
    """``season`` is the starting year; ``status`` e.g. SCHEDULED or FINISHED."""
    params = {k: v for k, v in (("season", season), ("status", status)) if v is not None}
    return parse_matches(_get(f"competitions/{COMPETITIONS[league]}/matches", params, 3600, opener))


def standings(league: str, season: int | None = None, opener=None) -> list[dict]:
    params = {"season": season} if season is not None else {}
    return parse_standings(_get(f"competitions/{COMPETITIONS[league]}/standings", params, 6 * 3600, opener))
