"""The Odds API v4: live odds, meant only for an already shortlisted set of matches.

Free plan: 500 credits per month. A credit is not a request: one odds call costs
``len(markets) x len(regions)`` credits (h2h+totals in one region = 2). The persistent monthly
budget charges that cost before each call and adopts the provider's own ``x-requests-used``
count when it is higher. Pass ``event_ids`` to restrict a call to shortlisted matches.
Key: ``ODDS_API_KEY`` in .env (query parameter ``apiKey``; stripped from cache keys and errors).

Docs: https://the-odds-api.com/liveapi/guides/v4/
"""
from __future__ import annotations

import json
import urllib.parse

from . import _http as H
from .teams import team_key

BASE = "https://api.the-odds-api.com/v4"
MONTHLY_CREDITS = 500
SPORTS = {  # football-data.co.uk code -> The Odds API sport key
    "E0": "soccer_epl", "E1": "soccer_efl_champ", "SP1": "soccer_spain_la_liga",
    "SP2": "soccer_spain_segunda_division", "I1": "soccer_italy_serie_a", "I2": "soccer_italy_serie_b",
    "D1": "soccer_germany_bundesliga", "F1": "soccer_france_ligue_one", "F2": "soccer_france_ligue_two",
    "N1": "soccer_netherlands_eredivisie", "P1": "soccer_portugal_primeira_liga",
}
_cache = H.DiskCache("odds_api")
_limiter = H.RateLimiter(1.0)


def credit_cost(markets: list[str], regions: list[str]) -> int:
    return len(markets) * len(regions)


def _budget() -> H.Budget:
    return H.Budget("odds_api", MONTHLY_CREDITS, "month")


def parse_odds(data: list) -> list[dict]:
    """One row per event x bookmaker with 1X2 and O/U 2.5 prices where offered."""
    rows = []
    for ev in data:
        h, a = ev["home_team"], ev["away_team"]
        for bm in ev.get("bookmakers", []):
            row = {"event_id": ev["id"], "commence_time": ev["commence_time"], "home": h, "away": a,
                   "home_key": team_key(h), "away_key": team_key(a), "bookmaker": bm["key"],
                   "odds_h": None, "odds_d": None, "odds_a": None, "ou_over": None, "ou_under": None}
            for mk in bm.get("markets", []):
                if mk["key"] == "h2h":
                    for o in mk["outcomes"]:
                        col = {h: "odds_h", a: "odds_a", "Draw": "odds_d"}.get(o["name"])
                        if col:
                            row[col] = o["price"]
                elif mk["key"] == "totals":
                    for o in mk["outcomes"]:
                        if o.get("point") == 2.5:
                            row["ou_over" if o["name"] == "Over" else "ou_under"] = o["price"]
            rows.append(row)
    return rows


def odds(league: str, event_ids: list[str] | None = None, markets=("h2h", "totals"), regions=("eu",),
         opener=None, budget: H.Budget | None = None) -> list[dict]:
    markets, regions = list(markets), list(regions)
    params = {"regions": ",".join(regions), "markets": ",".join(markets), "oddsFormat": "decimal"}
    if event_ids:
        params["eventIds"] = ",".join(sorted(event_ids))
    key = H.api_key("ODDS_API_KEY") if opener is None else "test-key"
    url = f"{BASE}/sports/{SPORTS[league]}/odds?{urllib.parse.urlencode({**params, 'apiKey': key})}"
    budget = budget or _budget()
    body, headers = H.fetch(url, cache=_cache, ttl=600, limiter=_limiter, budget=budget,
                            cost=credit_cost(markets, regions), opener=opener, retries=0)
    if headers.get("x-requests-used", "").isdigit():
        budget.adopt(int(headers["x-requests-used"]))
    return parse_odds(json.loads(body))
