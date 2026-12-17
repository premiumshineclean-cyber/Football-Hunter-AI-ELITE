"""Authenticated, read-only HTTP bridge for Custom GPT Actions."""
from __future__ import annotations

import hmac
import os
from datetime import datetime, timedelta, timezone

from fastapi import Depends, FastAPI, HTTPException, Request, Security
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select

from football_hunter import service as S
from football_hunter.analytics import simulation as SIM
from football_hunter.data.statsbomb_import import fixture_player_sot_leaders
from football_hunter.config import get_settings
from football_hunter.db import models as D
from football_hunter.db.session import session_scope
from football_hunter.football_tools_api import router as football_tools_router
from football_hunter.mobile_app import router as mobile_app_router

app = FastAPI(
    title="Football Hunter AI ELITE Bridge",
    version="1.0.0",
    description="Authenticated read-only access to Football Hunter match data and analysis.",
    docs_url=None,
    redoc_url=None,
    openapi_url="/bridge/openapi.json",
)
bearer = HTTPBearer(auto_error=False)


def authorize(credentials: HTTPAuthorizationCredentials | None = Security(bearer)):
    expected = os.getenv("BRIDGE_API_TOKEN", "").strip()
    supplied = credentials.credentials if credentials else ""
    if len(expected) < 32:
        raise HTTPException(status_code=503, detail="Bridge authentication is not configured.")
    if not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Invalid bearer token.")
    return True


@app.get("/bridge/health", include_in_schema=False)
def health():
    """Liveness probe for Railway/Docker: no authentication, no data, no database access."""
    return {"status": "ok"}


@app.get("/bridge/v1/status")
def status(_: bool = Depends(authorize)):
    now = datetime.now(timezone.utc)
    today_start, today_end = S.amsterdam_day_bounds(now)
    tomorrow_start, tomorrow_end = S.amsterdam_day_bounds(now, 1)
    with session_scope() as db:
        total = db.scalar(select(func.count()).select_from(D.Fixture)) or 0
        today = len(S.fixtures_between(db, today_start, today_end))
        tomorrow = len(S.fixtures_between(db, tomorrow_start, tomorrow_end))
        providers = db.scalars(select(D.DataSource)).all()
        return {
            "service": "Football Hunter AI ELITE",
            "status": "online",
            "checked_at_utc": now.isoformat(),
            "timezone": "Europe/Amsterdam",
            "fixtures_total": total,
            "fixtures_today": today,
            "fixtures_tomorrow": tomorrow,
            "sources": [
                {"name": p.name, "last_success_at": p.last_success_at.isoformat() if p.last_success_at else None,
                 "has_error": bool(p.last_error)}
                for p in providers
            ],
        }


@app.get("/bridge/v1/fixtures")
def fixtures(day: str = "today", limit: int = 20, _: bool = Depends(authorize)):
    day_offsets = {"yesterday": -1, "today": 0, "tomorrow": 1}
    if day != "live" and day not in day_offsets:
        raise HTTPException(status_code=400, detail="day must be yesterday, today, tomorrow, or live")
    limit = max(1, min(limit, 200))
    now = datetime.now(timezone.utc)
    if day == "live":
        start, end = now - timedelta(days=1), now + timedelta(days=1)
    else:
        start, end = S.amsterdam_day_bounds(now, day_offsets[day])
    with session_scope() as db:
        rows = S.fixtures_between(db, start, end)
        if day == "live":
            rows = [x for x in rows if x.status in S.LIVE_STATUSES]
        rows.sort(key=lambda x: x.kickoff)
        return {
            "day": day,
            "timezone": "Europe/Amsterdam",
            "count": len(rows[:limit]),
            "fixtures": [
                {
                    "id": x.id,
                    "kickoff_utc": (x.kickoff if x.kickoff.tzinfo else x.kickoff.replace(tzinfo=timezone.utc)).isoformat(),
                    "home": x.home_team.name,
                    "away": x.away_team.name,
                    "league": x.league.name if x.league else None,
                    "status": x.status,
                    "home_goals": x.home_goals,
                    "away_goals": x.away_goals,
                    "source": x.source,
                } for x in rows[:limit]
            ],
        }


@app.get("/bridge/v1/opportunities")
def opportunities(days: int = 2, market: str | None = None, limit: int = 10, _: bool = Depends(authorize)):
    days = max(1, min(days, 7))
    limit = max(1, min(limit, 20))
    with session_scope() as db:
        scans = S.scan_opportunities(db, days=days)
        ranked = S.rank_opportunities(scans, market)
        output = []
        for row in ranked[:limit]:
            fx, analysis, m = row["fixture"], row["analysis"], row["market"]
            kickoff = fx.kickoff if fx.kickoff.tzinfo else fx.kickoff.replace(tzinfo=timezone.utc)
            lo, hi = m["interval"]
            output.append({
                "fixture_id": fx.id,
                "match": f"{fx.home_team.name} - {fx.away_team.name}",
                "league": fx.league.name if fx.league else None,
                "kickoff_utc": kickoff.astimezone(timezone.utc).isoformat(),
                "market": m["label"],
                "estimated_probability": round(m["probability"], 4),
                "probability_interval": [round(lo, 4), round(hi, 4)],
                "sample_size": m["sample"],
                "potential_score": m["potential"],
                "data_reliability": analysis["reliability"],
                "overall_score": m["overall"],
                "confidence": m["confidence"],
                "reasons_for": m["reasons_for"][:3],
                "reasons_against": m["reasons_against"][:3],
                "risks": analysis["risks"][:3],
            })
        return {
            "days_ahead": days,
            "count": len(output),
            "method": "statistical screening; not a guarantee or betting instruction",
            "opportunities": output,
        }


@app.get("/bridge/v1/strongest")
def strongest(mode: str = "balanced", days: int = 2, limit: int = 10, league: str | None = None,
              _: bool = Depends(authorize)):
    """Fused, strictly filtered selections (model + form + market + Elo). Read-only."""
    if mode not in {"balanced", "value", "probability"}:
        raise HTTPException(status_code=400, detail="mode must be balanced, value, or probability")
    days = max(1, min(days, 3))
    limit = max(1, min(limit, 10))
    settings = get_settings()
    with session_scope() as db:
        rows = S.intelligence_scan(db, days=days, league=league, max_age_hours=settings.max_data_age_hours, mode=mode)
        picks = S.strongest_picks(rows, mode, limit, min_reliability_score=settings.strongest_min_score,
                                  min_conservative_ev=settings.strongest_min_conservative_ev,
                                  min_conservative_probability=settings.strongest_min_probability)
        output = []
        for row in picks:
            fx, e = row["fixture"], row["evaluation"]
            kickoff = fx.kickoff if fx.kickoff.tzinfo else fx.kickoff.replace(tzinfo=timezone.utc)
            output.append({
                "fixture_id": fx.id,
                "match": f"{fx.home_team.name} - {fx.away_team.name}",
                "league": fx.league.name if fx.league else None,
                "kickoff_utc": kickoff.astimezone(timezone.utc).isoformat(),
                "market": e.market, "selection": e.selection, "label": e.label,
                "fused_probability": round(e.probability, 4),
                "conservative_probability": round(e.conservative, 4),
                "fair_odds": round(e.fair_odds, 3),
                "price": e.price, "bookmaker": e.bookmaker,
                "conservative_ev": round(e.conservative_ev, 4) if e.conservative_ev is not None else None,
                "strength_score": e.score, "tier": e.tier,
                "signals": [{"family": s.family, "probability": round(s.probability, 4), "weight": round(s.weight, 3)}
                            for s in e.signals],
                "source_spread": round(e.spread, 4),
                "reasons": e.reasons[:3], "warnings": e.warnings[:3],
            })
    return {"mode": mode, "days_ahead": days, "count": len(output), "scanned_fixtures": len(rows),
            "method": "log-odds fusion of independent sources with strict agreement filters; not a guarantee",
            "selections": output}


@app.get("/bridge/v1/correct-score/{fixture_id}")
def correct_score(fixture_id: int, simulations: int = 100000,
                  _: bool = Depends(authorize)):
    """Top exact scores and available StatsBomb player SoT data; read-only."""
    simulations = max(10000, min(int(simulations), 200000))
    with session_scope() as db:
        fx = db.get(D.Fixture, fixture_id)
        if fx is None:
            raise HTTPException(status_code=404, detail="Fixture not found.")
        pred = S.predict_fixture(db, fx)
        if not pred:
            raise HTTPException(status_code=422, detail="Insufficient historical data for a score model.")
        report = SIM.simulate_scorelines(
            pred["matrix"], simulations=simulations, seed=7, top_n=7
        )
        scores = []
        for item in report["top_scores"]:
            probability = float(item["exact_probability"])
            lo, hi = SIM.wilson_interval(
                item["simulated_probability"], report["simulations"]
            )
            scores.append({
                "score": item["score"],
                "probability": probability,
                "miss_probability": max(0.0, 1.0 - probability),
                "monte_carlo_95_interval": [lo, hi],
                "simulated_probability": float(item["simulated_probability"]),
            })
        players = fixture_player_sot_leaders(db, fx)
        return {
            "fixture_id": fx.id,
            "match": f"{fx.home_team.name} - {fx.away_team.name}",
            "scores": scores,
            "player_shots_on_target": players,
            "simulations": report["simulations"],
            "calibrated_correct_score": False,
            "interval_note": "Monte Carlo sampling interval only; not predictive model confidence.",
            "risk_note": "Miss probability is 1 minus the model probability of that exact score.",
        }


@app.get("/bridge/v1/full-analysis")
def full_analysis(days: int = 2, mode: str = "balanced", record: bool = True, _: bool = Depends(authorize)):
    """One press: every engine on the same fixtures, merged into sections and ranked advice.

    The recommendations are frozen in the track record (origin "app") so /record later shows
    whether they won or lost.
    """
    from football_hunter import full_analysis as FA

    if mode not in {"balanced", "value", "probability"}:
        raise HTTPException(status_code=400, detail="mode must be balanced, value, or probability")
    days = max(1, min(days, 3))
    with session_scope() as db:
        return FA.run(db, days=days, mode=mode, record=record)


@app.get("/bridge/v1/record")
def record(days: int = 30, origin: str | None = None, _: bool = Depends(authorize)):
    """Audited track record of published selections (results, ROI and closing-line value)."""
    from football_hunter import track_record as TR

    days = max(0, min(days, 3650))
    with session_scope() as db:
        TR.settle_picks(db)
        stats = TR.summary(db, days or None, origin=(origin or None) and origin[:16])
    stats["hit_ci"] = list(stats["hit_ci"])
    for block in list(stats["by_tier"].values()) + list(stats["by_market"].values()) + list(stats["by_mode"].values()):
        block["hit_ci"] = list(block["hit_ci"])
    return {"method": "picks frozen at publication with their price; flat one-unit stakes; "
                      "CLV against the sharp no-vig closing line", **stats}


# ---------------------------------------------------------------------------
# Web performance page (separate read-only key; never the bridge token)
# ---------------------------------------------------------------------------
PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                                "img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
}


def _page_days(days: int) -> int | None:
    return max(0, min(days, 3650)) or None


@app.get("/performance", response_class=HTMLResponse, include_in_schema=False)
def performance_page(request: Request, days: int = 30):
    from football_hunter import performance as P

    key = P.page_access(request)
    with session_scope() as db:
        data = P.collect(db, _page_days(days))
    return HTMLResponse(P.render(data, key), headers=PAGE_HEADERS)


@app.get("/performance/data.json", include_in_schema=False)
def performance_data(request: Request, days: int = 30):
    from football_hunter import performance as P

    P.page_access(request)
    with session_scope() as db:
        data = P.collect(db, _page_days(days))
    return JSONResponse(P.json_safe(data), headers={k: v for k, v in PAGE_HEADERS.items()
                                                     if k != "Content-Security-Policy"})


# Mobile PWA served by the same authenticated bridge and data engine.
app.include_router(mobile_app_router)

# Read-only views over the standalone football/ tools package (same bearer token as /bridge).
app.include_router(football_tools_router, dependencies=[Depends(authorize)])
