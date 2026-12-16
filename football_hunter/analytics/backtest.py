"""Leakage-free walk-forward backtest of the opportunity scorer.

Each match is predicted with only results played strictly before its kickoff. The test period is
every season after the first ``min_train_seasons`` (football-quant skill, section 1.2); with a single
season there is no later season to test, so the last ``test_fraction`` of matches is used and the
report says so in ``split``. Results are compared against the naive baseline (the competition base
rate at that time). No thresholds are tuned here: the report is evaluation only.

Simulated value bets are priced only at pre-closing prices (``bet_odds``). Closing prices
(``closing_odds``) are never a bet price: they only give each bet its closing-line value,
odds_taken x fair closing probability - 1, with the closing set de-margined by Shin.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np

from football_hunter.core.devig import devig
from football_hunter.core.stats import bootstrap_ci  # noqa: F401  (re-exported)

from football_hunter.analytics import metrics as X
from football_hunter.analytics.opportunity import MARKETS, Result, ResultIndex, _team_key, analyze_fixture, wilson

# A result is treated as known 2.5 hours after kickoff (full time + margin). Using the
# time the system happened to import it would wrongly hide most imported history.
RESULT_AVAILABLE_AFTER = timedelta(hours=2, minutes=30)
VALUE_THRESHOLD = 0.05


def season_of(kickoff: datetime) -> str:
    """Season label of the football-data.co.uk files (July boundary): 2025-07-01 .. 2026-06-30 is "2526"."""
    from football_hunter.data.football_data_uk import season_code
    return season_code(kickoff.date())


def _roi(bets: list[dict]) -> dict:
    n = len(bets)
    returns = [(b["odds"] - 1) if b["won"] else -1.0 for b in bets]
    profit = sum(returns)
    wins = sum(b["won"] for b in bets)
    lo, hi = wilson(wins, n)
    clv = [b["clv"] for b in bets if b.get("clv") is not None]
    return {"n": n, "profit": profit, "roi": profit / n if n else None, "roi_ci95": bootstrap_ci(returns),
            "hit_rate": wins / n if n else None, "hit_ci": (lo, hi),
            "avg_odds": sum(b["odds"] for b in bets) / n if n else None,
            "clv_bets": len(clv), "mean_clv": float(np.mean(clv)) if clv else None, "clv_ci95": bootstrap_ci(clv)}


def _clv(odds: float, market: str, selection: str, closing: dict) -> float | None:
    """odds_taken x fair closing probability - 1, from the complete closing set of that market."""
    sels = [(sel, price) for (mk, sel), price in closing.items() if mk == market and price and price > 1]
    names = [sel for sel, _ in sels]
    if selection not in names or len(sels) < (3 if market == "1X2" else 2):
        return None
    fair = devig([price for _, price in sels], "shin")
    return odds * fair[names.index(selection)] - 1


def backtest(results: list[Result], min_history: int = 60, test_fraction: float = 0.3,
             closing_odds: dict | None = None, bet_odds: dict | None = None,
             min_train_seasons: int = 1) -> dict:
    """Season walk-forward evaluation; with pre-closing prices it also simulates flat 1-unit value
    bets, and closing prices then give each bet its closing-line value."""
    rows = sorted((r._replace(fetched_at=r.kickoff + RESULT_AVAILABLE_AFTER) for r in results),
                  key=lambda r: r.kickoff)
    if len(rows) < min_history + 20:
        return {"insufficient": f"أقل من {min_history + 20} مباراة منتهية؛ لا يمكن إجراء اختبار رجعي موثوق."}
    index = ResultIndex(rows)
    seasons = sorted({season_of(r.kickoff) for r in rows})
    if len(seasons) > min_train_seasons:
        first_test = seasons[min_train_seasons]
        start = next(i for i, r in enumerate(rows) if season_of(r.kickoff) >= first_test)
        split = "season"
    else:
        start = max(min_history, int(len(rows) * (1 - test_fraction)))
        split = f"chronological (one season only; last {test_fraction:.0%} of matches)"
    recs = []
    bets = []
    for r in rows[start:]:
        a = analyze_fixture(index, r.home, r.away, r.league, r.kickoff - timedelta(seconds=1))
        if "markets" not in a:
            continue
        match_key = (_team_key(r.home), _team_key(r.away), r.kickoff.date())
        prices = (bet_odds or {}).get(match_key, {})
        closing = (closing_odds or {}).get(match_key, {})
        for key, spec in MARKETS.items():
            m = a["markets"][key]
            won = spec.test(r.hg, r.ag)
            recs.append({"market": key, "league": r.league or "—", "p": m["probability"], "base": m["base_rate"],
                         "y": won, "month": r.kickoff.strftime("%Y-%m"), "season": season_of(r.kickoff)})
            price = prices.get((spec.market, spec.selection))
            if price and price > 1 and m["probability"] * price - 1 >= VALUE_THRESHOLD:
                bets.append({"market": key, "odds": float(price), "won": won,
                             "clv": _clv(float(price), spec.market, spec.selection, closing)})
    if not recs:
        return {"insufficient": "لا توجد مباريات اختبار بتاريخ كافٍ."}

    def summarize(items):
        p, b, y = [i["p"] for i in items], [i["base"] for i in items], [i["y"] for i in items]
        n = len(items)
        lo, hi = wilson(sum((pp >= 0.5) == yy for pp, yy in zip(p, y)), n)
        return {"n": n, "brier": X.brier(p, y), "brier_baseline": X.brier(b, y), "log_loss": X.log_loss(p, y),
                "accuracy": X.accuracy(p, y), "accuracy_ci": (lo, hi), "calibration": X.calibration(p, y, 5)}

    def group(field):
        out = {}
        for rec in recs:
            out.setdefault(rec[field], []).append(rec)
        return {k: summarize(v) for k, v in sorted(out.items()) if len(v) >= 30}

    roi = None
    if bets:
        by_market: dict[str, list[dict]] = {}
        for bet in bets:
            by_market.setdefault(bet["market"], []).append(bet)
        roi = {"overall": _roi(bets), "by_market": {k: _roi(v) for k, v in by_market.items() if len(v) >= 20},
               "threshold": VALUE_THRESHOLD, "benchmark": "pre-closing"}
    return {"overall": summarize(recs), "by_market": group("market"), "by_league": group("league"),
            "by_month": group("month"), "by_season": group("season"), "split": split,
            "train_matches": start, "test_matches": len(rows) - start, "roi": roi}
