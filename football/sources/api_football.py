"""API-Football v3 (api-sports.io): fixtures, line-ups, injuries.

Free plan: 100 requests per day, so every response is cached on disk and a persistent daily budget
refuses the 101st call before it is sent. Key: ``API_FOOTBALL_KEY`` in .env (header
``x-apisports-key``; never cached, logged or returned).

Docs: https://www.api-football.com/documentation-v3
"""
from __future__ import annotations

import json
import urllib.parse

from . import _http as H
from .teams import team_key

BASE = "https://v3.football.api-sports.io"
DAILY_LIMIT = 100
LEAGUE_IDS = {  # football-data.co.uk code -> API-Football league id
    "E0": 39, "E1": 40, "SP1": 140, "SP2": 141, "I1": 135, "I2": 136, "D1": 78, "F1": 61, "F2": 62,
    "N1": 88, "P1": 94,
}
TTL = {"fixtures": 6 * 3600, "lineups": 24 * 3600, "injuries": 6 * 3600}

_cache = H.DiskCache("api_football")
_limiter = H.RateLimiter(1.0)


def _budget() -> H.Budget:
    return H.Budget("api_football", DAILY_LIMIT, "day")


def _get(path: str, params: dict, ttl: float, opener=None, budget: H.Budget | None = None) -> dict:
    url = f"{BASE}/{path}?{urllib.parse.urlencode(params)}"
    key = H.api_key("API_FOOTBALL_KEY") if opener is None else "test-key"
    body, _ = H.fetch(url, cache=_cache, ttl=ttl, limiter=_limiter, headers={"x-apisports-key": key},
                      budget=budget or _budget(), opener=opener, retries=0)
    data = json.loads(body)
    errs = data.get("errors")
    if errs:  # API-Football answers 200 with an "errors" object for bad keys, plans and limits
        raise H.SourceError(f"api-football {path}: {list(errs) if isinstance(errs, dict) else errs}")
    return data


def parse_fixtures(data: dict) -> list[dict]:
    out = []
    for it in data.get("response", []):
        f, t, g = it["fixture"], it["teams"], it.get("goals") or {}
        out.append({
            "fixture_id": f["id"], "date": f["date"], "status": (f.get("status") or {}).get("short"),
            "league_id": (it.get("league") or {}).get("id"), "season": (it.get("league") or {}).get("season"),
            "home": t["home"]["name"], "away": t["away"]["name"],
            "home_key": team_key(t["home"]["name"]), "away_key": team_key(t["away"]["name"]),
            "home_goals": g.get("home"), "away_goals": g.get("away"),
        })
    return out


def parse_lineups(data: dict) -> list[dict]:
    return [{
        "team": it["team"]["name"], "team_key": team_key(it["team"]["name"]),
        "formation": it.get("formation"),
        "start_xi": [p["player"]["name"] for p in it.get("startXI") or []],
        "substitutes": [p["player"]["name"] for p in it.get("substitutes") or []],
    } for it in data.get("response", [])]


def parse_injuries(data: dict) -> list[dict]:
    return [{
        "fixture_id": (it.get("fixture") or {}).get("id"), "team": it["team"]["name"],
        "team_key": team_key(it["team"]["name"]), "player": it["player"]["name"],
        "type": it["player"].get("type"), "reason": it["player"].get("reason"),
    } for it in data.get("response", [])]


def fixtures(league: str, season: int, date: str | None = None, opener=None, budget=None) -> list[dict]:
    """``season`` is the starting year (2026 for 2026/27); ``date`` YYYY-MM-DD narrows it."""
    params = {"league": LEAGUE_IDS[league], "season": season}
    if date:
        params["date"] = date
    return parse_fixtures(_get("fixtures", params, TTL["fixtures"], opener, budget))


def lineups(fixture_id: int, opener=None, budget=None) -> list[dict]:
    return parse_lineups(_get("fixtures/lineups", {"fixture": fixture_id}, TTL["lineups"], opener, budget))


def injuries(fixture_id: int, opener=None, budget=None) -> list[dict]:
    return parse_injuries(_get("injuries", {"fixture": fixture_id}, TTL["injuries"], opener, budget))
