"""Read-only JSON endpoints over the standalone `football/` tools package.

Mounted on the bridge behind the same bearer-token check as the other /bridge routes.
Nothing here writes files, sends notifications or places bets:
  * value-scan   runs tools.value_scanner.scan on football/data/fixtures.csv (+ models/<div>.json if present)
  * bet-report   runs tools.bet_tracker.report on football/data/bets.csv
  * news-alerts  reads the public RSS feeds in football/config/sources.json and matches them to the
                 watchlist, without the CLI's Telegram message or its data/news_seen.json bookkeeping
"""
from __future__ import annotations

import json
import math
import os
import xml.etree.ElementTree as ET
from pathlib import Path

from fastapi import APIRouter, Query

router = APIRouter(prefix="/football/v1", tags=["football-tools"])

_DIVS = {"E0", "E1", "E2", "E3", "EC", "SC0", "SC1", "D1", "D2", "SP1", "SP2", "I1", "I2",
         "F1", "F2", "N1", "B1", "P1", "T1", "G1"}


def football_dir() -> Path:
    """Root of the football/ package; FOOTBALL_DIR overrides it (used by tests)."""
    env = os.getenv("FOOTBALL_DIR", "").strip()
    return Path(env) if env else Path(__file__).resolve().parent.parent / "football"


def _clean(v):
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


@router.get("/value-scan")
def value_scan(
    div: str = Query("E0", description="football-data.co.uk division code, e.g. E0"),
    bankroll: float = Query(1000.0, gt=0, le=10_000_000),
    only_bets: bool = Query(False, description="Only rows with a recommended stake"),
    limit: int = Query(100, ge=1, le=1000),
):
    import pandas as pd

    from football.tools.dixon_coles import DixonColes
    from football.tools.value_scanner import scan

    div = div.upper()
    if div not in _DIVS:
        return {"rows": [], "count": 0, "note": f"Unknown division code {div!r}."}
    root = football_dir()
    fixtures_path = root / "data" / "fixtures.csv"
    if not fixtures_path.exists():
        return {"rows": [], "count": 0,
                "note": "No football/data/fixtures.csv yet: run scripts/download_data.py first."}
    fx = pd.read_csv(fixtures_path, encoding_errors="replace")
    if "Div" in fx.columns:
        fx = fx[fx["Div"] == div]
    model_path = root / "models" / f"{div}.json"
    model = DixonColes.load(model_path) if model_path.exists() else None
    out = scan(fx, model=model, bankroll=bankroll)
    rows = [] if out.empty else [
        {k: _clean(v) for k, v in r.items()} for r in out.to_dict(orient="records")
    ]
    if only_bets:
        rows = [r for r in rows if r.get("stake")]
    return {
        "div": div,
        "model": model_path.name if model else None,
        "note": None if model else "No trained model for this division: market-only probabilities.",
        "count": len(rows),
        "rows": rows[:limit],
    }


@router.get("/bet-report")
def bet_report():
    from football.tools import bet_tracker as T

    log = football_dir() / "data" / "bets.csv"
    rows = T.read(log)
    rep = T.report(rows)
    if not rows:
        rep["note"] = "No football/data/bets.csv yet: log bets with `python -m tools.bet_tracker add`."
    return rep


@router.get("/news-alerts")
def news_alerts(limit: int = Query(50, ge=1, le=500)):
    from football.tools import news_monitor as N

    root = football_dir()
    cfg_path = root / "config" / "sources.json"
    if not cfg_path.exists():
        return {"alerts": [], "errors": [], "lineup_window": [],
                "note": "No football/config/sources.json."}
    cfg = json.loads(cfg_path.read_text())
    teams = cfg.get("watchlist", [])
    kws = cfg.get("keywords", N.DEFAULT_KEYWORDS)
    alerts, errors, seen = [], [], set()
    for feed in cfg.get("feeds", []):
        url = feed["url"] if isinstance(feed, dict) else feed
        name = feed.get("name", url) if isinstance(feed, dict) else url
        try:
            items = N.fetch_feed(url, timeout=10)
        except (OSError, ET.ParseError, ValueError) as e:
            errors.append({"feed": name, "error": type(e).__name__})
            continue
        for it in items:
            t, k = N.match_item(it, teams, kws)
            key = it["link"] or it["title"]
            if not (t and k) or key in seen:
                continue
            seen.add(key)
            alerts.append({"feed": name, "teams": t, "keywords": k[:3], **it})
    fixtures = root / "data" / "fixtures.csv"
    window = N.lineup_window(str(fixtures), cfg.get("lineup_window_min", 75)) if fixtures.exists() else []
    return {"count": len(alerts), "alerts": alerts[:limit], "errors": errors, "lineup_window": window}


@router.get("/odds")
def odds_calculator(
    odds: str = Query(..., description="decimal odds of one market, comma-separated, e.g. 2.10,3.40,3.60"),
    method: str = Query("power", pattern="^(multiplicative|proportional|additive|power|shin|odds_ratio)$"),
    p: float | None = Query(None, gt=0, lt=1, description="your probability for the first outcome"),
    bankroll: float = Query(1000.0, gt=0, le=10_000_000),
):
    """De-margin one market with the app's core maths; optional EV and capped quarter-Kelly stake."""
    from football.tools import odds as O

    try:
        prices = [float(x) for x in odds.replace(" ", "").split(",") if x]
    except ValueError:
        return {"error": "odds must be numbers separated by commas"}
    if not 2 <= len(prices) <= 3 or any(not math.isfinite(x) or x <= 1.0 for x in prices):
        return {"error": "give 2 or 3 decimal odds, each greater than 1"}
    fair = O.devig(prices, method)
    out = {"method": method, "margin": round(O.overround(prices), 6),
           "outcomes": [{"odds": o, "fair_probability": round(q, 6), "fair_odds": round(1 / q, 4)}
                        for o, q in zip(prices, fair)]}
    if p is not None:
        ev, full = O.ev(prices[0], p), O.kelly_fraction(prices[0], p)
        # football/tools/odds.stake: quarter Kelly, at most 2 % of the bankroll, no bet under 2 % EV
        out["first_outcome"] = {"probability": p, "ev": round(ev, 6), "full_kelly": round(full, 6),
                                "stake": O.stake(prices[0], p, bankroll),
                                "capped_by": "min_edge" if ev < 0.02 else "cap" if full * 0.25 > 0.02 else None}
    return out


@router.get("/checklist")
def checklist(
    edge: float = Query(..., ge=-100, le=100, description="expected value in percent"),
    agree: str = Query(..., pattern="^(yes|partly|no)$", description="model and sharp market agree"),
    news: str = Query("unknown", pattern="^(confirmed|expected|unknown|against)$"),
    market: str = Query("medium", pattern="^(sharp|medium|thin)$"),
    sample: str = Query("ok", pattern="^(good|ok|poor)$"),
    clv_timing: str = Query("neutral", pattern="^(early|neutral|late)$"),
    bankroll_ok: str = Query("yes", pattern="^(yes|no)$"),
):
    """Pre-bet checklist (football/tools/match_checklist): 100-point score, verdict and its parts."""
    from football.tools import match_checklist as MC

    total, parts = MC.score(edge, agree, news, market, sample, clv_timing, bankroll_ok)
    warning = parts.pop("warning", None)
    return {"score": total, "verdict": MC.verdict(total), "parts": parts,
            "warnings": [warning] if warning else []}
