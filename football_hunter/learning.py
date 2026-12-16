"""Learning memory: what your own saved bets, checked against real results, say about them.

Uploaded tickets are OCR output, so nothing here is trusted blindly. A bet counts only once
it has been **confirmed by you** and **matched to a stored fixture** whose final score grades
the selection. Everything else is reported as unlinked or ungradable rather than guessed at.

The useful part is the comparison: for each graded bet the bot works out what its own goals
model would have said **at that match's kick-off**, using only matches played before it (the
prediction path filters history by ``as_of``, so a result can never leak into the opinion that
is supposed to have preceded it). That answers the question a losing ticket actually raises —
"would the bot have warned me?" — with a number instead of hindsight.

No model weight is ever changed from a screenshot. This memory is for the reader.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from football_hunter import service as S
from football_hunter.analytics import lossreview as LR
from football_hunter.analytics.personal import odds_band
from football_hunter.db import models as D

MIN_PATTERN = 5  # below this a rate is noise
MODEL_SAMPLE = 25  # most recent graded bets to ask the model about (a refit per fixture is slow)
DISAGREE_BELOW = 0.40  # the model "disagreed" when it gave the selection less than this


def _finished(s: Session, days: int | None) -> list[dict]:
    q = select(D.Fixture).where(D.Fixture.status == "FINISHED", D.Fixture.home_goals.is_not(None),
                                D.Fixture.away_goals.is_not(None))
    if days:
        q = q.where(D.Fixture.kickoff >= datetime.now(timezone.utc) - timedelta(days=days + 400))
    out = []
    for fx in s.scalars(q):
        out.append({"id": fx.id, "home": fx.home_team.name, "away": fx.away_team.name,
                    "hg": fx.home_goals, "ag": fx.away_goals,
                    "league": fx.league.name if fx.league else None, "kickoff": S._utc(fx.kickoff)})
    return out


def linked_bets(s: Session, user_id: int, days: int | None = None) -> dict:
    """Confirmed bets matched to stored fixtures and graded from the real final score."""
    q = select(D.HistoricalBet).where(D.HistoricalBet.user_id == user_id)
    if days:
        q = q.where(D.HistoricalBet.created_at >= datetime.now(timezone.utc) - timedelta(days=days))
    bets = list(s.scalars(q.order_by(D.HistoricalBet.created_at.desc())))
    fixtures = _finished(s, days) if bets else []
    linked, unlinked, ungradable = [], 0, 0
    for bet in bets:
        row = {"home_team": bet.home_team, "away_team": bet.away_team, "market": bet.market,
               "selection": bet.selection, "odds": bet.odds, "league": bet.league,
               "is_accumulator": bet.is_accumulator, "result": bet.result}
        fx = LR.link_bet(row, fixtures)
        if fx is None:
            unlinked += 1
            continue
        won = LR.grade(bet.market, bet.selection, fx["hg"], fx["ag"])
        if won is None:
            ungradable += 1
            continue
        linked.append({**row, "won": won, "fixture_id": fx["id"], "score": (fx["hg"], fx["ag"]),
                       "league": bet.league or fx["league"], "kickoff": fx["kickoff"]})
    return {"total": len(bets), "linked": linked, "unlinked": unlinked, "ungradable": ungradable}


def model_opinions(s: Session, linked: list[dict], limit: int = MODEL_SAMPLE) -> list[dict]:
    """What the goals model would have said at kick-off for the most recent graded bets.

    Walk-forward: the prediction reads only matches played before that kick-off, so a bet's
    own result can never inform the opinion it is being compared against.
    """
    out = []
    for bet in sorted(linked, key=lambda b: b["kickoff"], reverse=True)[:limit]:
        fx = s.get(D.Fixture, bet["fixture_id"])
        if fx is None:
            continue
        try:
            pred = S.predict_fixture(s, fx)
        except Exception:  # noqa: BLE001 - a model failure must not break the memory
            pred = None
        probability = None
        if pred:
            market = (pred.get("markets") or {}).get(bet["market"] or "")
            if isinstance(market, dict):
                probability = market.get((bet["selection"] or "").lower())
        out.append({**bet, "model_probability": probability})
    return out


def memory(s: Session, user_id: int, days: int | None = None, model_sample: int = MODEL_SAMPLE) -> dict:
    """The full picture: hit rate, weak spots, and how often the model disagreed with a loss."""
    base = linked_bets(s, user_id, days)
    linked = base["linked"]
    hits = sum(1 for b in linked if b["won"])
    overall = hits / len(linked) if linked else None

    def group(key):
        groups: dict[str, list[dict]] = defaultdict(list)
        for b in linked:
            groups[key(b) or "غير معروف"].append(b)
        return {k: {"n": len(rows), "wins": sum(1 for r in rows if r["won"]), "reliable": len(rows) >= MIN_PATTERN}
                for k, rows in groups.items()}

    weak = []
    dimensions = (("السوق", group(lambda b: b["market"])), ("نطاق السعر", group(odds_band)),
                  ("المنافسة", group(lambda b: b["league"])),
                  ("النوع", group(lambda b: "تراكمي" if b.get("is_accumulator") else "فردي")))
    for name, groups in dimensions:
        for key, v in groups.items():
            if v["reliable"] and overall is not None and v["wins"] / v["n"] < overall - 0.15:
                weak.append(f"{name} «{key}»: فزت في {v['wins']} من {v['n']} مقابل {overall:.0%} إجمالاً")

    opinions = model_opinions(s, linked, model_sample) if linked else []
    rated = [o for o in opinions if o["model_probability"] is not None]
    agreed = [o for o in rated if o["model_probability"] >= DISAGREE_BELOW]
    disagreed = [o for o in rated if o["model_probability"] < DISAGREE_BELOW]
    warned_losses = [o for o in disagreed if not o["won"]]
    return {
        "total": base["total"], "graded": len(linked), "unlinked": base["unlinked"],
        "ungradable": base["ungradable"], "wins": hits, "hit_rate": overall,
        "by_market": group(lambda b: b["market"]), "by_band": group(odds_band),
        "weak_patterns": weak,
        "model": {
            "rated": len(rated),
            "agreed_n": len(agreed), "agreed_hit_rate": (sum(1 for o in agreed if o["won"]) / len(agreed)
                                                         if agreed else None),
            "disagreed_n": len(disagreed), "disagreed_hit_rate": (sum(1 for o in disagreed if o["won"])
                                                                  / len(disagreed) if disagreed else None),
            "warned_losses": [
                {"match": f"{o['home_team']} × {o['away_team']}", "selection": o["selection"],
                 "market": o["market"], "odds": o["odds"], "probability": o["model_probability"],
                 "score": o["score"]} for o in warned_losses[:5]],
        },
        "recent": [
            {"match": f"{b['home_team']} × {b['away_team']}", "market": b["market"], "selection": b["selection"],
             "odds": b["odds"], "won": b["won"], "score": b["score"]}
            for b in sorted(linked, key=lambda b: b["kickoff"], reverse=True)[:8]],
        "reliable": len(linked) >= 30,
    }
