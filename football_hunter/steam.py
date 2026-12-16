"""Sudden moves of the sharp line ("steam"): detection, alerts and an audited record.

When Pinnacle (or another sharp book) shortens a price quickly, it usually means money
or information (an injury, a line-up) reached the market before it spread. Soft books
often follow minutes later, so for a short time their old price can be worth more than
the new sharp line implies.

* Detection reads only stored prices: the sharp book's no-vig probability now against
  its lowest level over the previous hours. A move is reported only when it is fresh
  (the line changed recently) and at least ``min_delta`` probability points large.
* Quotes of one snapshot can be stored a few milliseconds apart, so changes within a
  short bucket are applied together; mixed half-updated states never count as moves.
* Every alert is frozen when detected and audited after kickoff: did the line keep
  moving until the close, did the selection win as often as the new price said, and
  what did the lagging price return. Nothing is edited after detection.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from football_hunter import service as S
from football_hunter import track_record as TR
from football_hunter.analytics import market as MK
from football_hunter.analytics.opportunity import wilson
from football_hunter.db import models as D

MIN_DELTA = 0.03  # probability points of the no-vig sharp line
WINDOW_HOURS = 6.0  # how far back the reference price may be
FRESH_MINUTES = 90  # the latest change must be this recent for a live alert
BUCKET_SECONDS = 120  # changes this close together belong to one snapshot
MAX_LEVEL = 3
PRICE_RANGE = (1.15, 15.0)
LAG_MAX_AGE_HOURS = 12.0
SETTLEABLE = {market for market, _ in TR.TESTS}


@dataclass
class Move:
    book: str
    market: str
    selection: str
    price_before: float
    price_now: float
    prob_before: float
    prob_now: float
    reference_at: datetime
    moved_at: datetime
    level: int
    lag: tuple[float, str, float] | None = None  # (price, bookmaker, age in hours) still above the new line

    @property
    def delta(self) -> float:
        return self.prob_now - self.prob_before

    @property
    def lag_ev(self) -> float | None:
        return self.lag[0] * self.prob_now - 1 if self.lag else None


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def timeline(quotes: list[MK.Quote], book: str, market: str) -> list[tuple[datetime, dict[str, float]]]:
    """Complete price states of one book and market after each change (bucketed snapshots)."""
    required = MK.required_selections(market)
    if not required:
        return []
    rows = sorted({(_utc(q.captured_at), q.selection, float(q.odds)) for q in quotes
                   if q.bookmaker == book and q.market == market and q.selection in required})
    state: dict[str, float] = {}
    out: list[tuple[datetime, dict[str, float]]] = []
    k = 0
    while k < len(rows):
        start = rows[k][0]
        end = start
        while k < len(rows) and (rows[k][0] - start).total_seconds() <= BUCKET_SECONDS:
            end = rows[k][0]
            state[rows[k][1]] = rows[k][2]
            k += 1
        if all(sel in state for sel in required) and (not out or out[-1][1] != state):
            out.append((end, dict(state)))
    return out


def _fair(prices: dict[str, float], required: tuple[str, ...]) -> dict[str, float] | None:
    try:
        return dict(zip(required, MK.devig([prices[s] for s in required])))
    except (ValueError, ZeroDivisionError, KeyError):
        return None


def detect_moves(quotes: list[MK.Quote], now: datetime, window_hours: float = WINDOW_HOURS,
                 fresh_minutes: float = FRESH_MINUTES, min_delta: float = MIN_DELTA) -> list[Move]:
    """Fresh sharp-line shortenings of at least ``min_delta``; the biggest per market and selection."""
    now = _utc(now)
    start = now - timedelta(hours=window_hours)
    pairs = {(q.bookmaker, q.market) for q in quotes
             if MK.is_sharp(q.bookmaker) and q.bookmaker not in MK.SYNTHETIC_BOOKS and q.market in SETTLEABLE}
    best: dict[tuple[str, str], Move] = {}
    for book, market in sorted(pairs):
        required = MK.required_selections(market)
        states = [row for row in timeline(quotes, book, market) if row[0] <= now]
        if len(states) < 2 or required is None:
            continue
        moved_at, prices_now = states[-1]
        if now - moved_at > timedelta(minutes=fresh_minutes):
            continue
        fair_now = _fair(prices_now, required)
        if fair_now is None:
            continue
        candidates: list[tuple[datetime, dict[str, float]]] = []
        for t, prices in states[:-1]:
            if t <= start:
                candidates = [(t, prices)]  # the state still in force when the window opened
            else:
                candidates.append((t, prices))
        fair_before = [(t, prices, _fair(prices, required)) for t, prices in candidates]
        for sel in required:
            options = [(fair[sel], t, prices[sel]) for t, prices, fair in fair_before if fair is not None]
            if not options:
                continue
            prob_before, reference_at, price_before = min(options)
            delta = fair_now[sel] - prob_before
            price_now = prices_now[sel]
            if (delta < min_delta or price_now >= price_before
                    or not PRICE_RANGE[0] <= price_now <= PRICE_RANGE[1]):
                continue
            move = Move(book, market, sel, price_before, price_now, prob_before, fair_now[sel], reference_at,
                        moved_at, min(MAX_LEVEL, int(delta / min_delta + 1e-9)))
            key = (market, sel)
            if key not in best or move.delta > best[key].delta:
                best[key] = move
    return sorted(best.values(), key=lambda m: m.delta, reverse=True)


def lagging_price(quotes: list[MK.Quote], market: str, selection: str, fair: float, now: datetime,
                  max_age_hours: float = LAG_MAX_AGE_HOURS) -> tuple[float, str, float] | None:
    """Best recent soft-book price still above the new fair line (positive expected value)."""
    latest: dict[str, MK.Quote] = {}
    for q in quotes:
        if (q.market == market and q.selection == selection and not MK.is_sharp(q.bookmaker)
                and q.bookmaker not in MK.SYNTHETIC_BOOKS and _utc(q.captured_at) <= now):
            if q.bookmaker not in latest or _utc(q.captured_at) >= _utc(latest[q.bookmaker].captured_at):
                latest[q.bookmaker] = q
    best = None
    for book, q in latest.items():
        age = (now - _utc(q.captured_at)).total_seconds() / 3600
        if age > max_age_hours or q.odds * fair <= 1:
            continue
        if best is None or q.odds > best[0]:
            best = (float(q.odds), book, age)
    return best


def scan(s: Session, now: datetime | None = None, hours_ahead: float = 72, **kw) -> list[dict]:
    """Fresh steam on every upcoming fixture, with the lagging soft price when one exists."""
    now = _utc(now) if now else datetime.now(timezone.utc)
    rows = []
    for group in S.group_fixtures(S.fixtures_between(s, now, now + timedelta(hours=hours_ahead))):
        fx = group[0]
        if fx.status not in ("SCHEDULED", "TIMED"):
            continue
        ids = [x.id for x in group]
        quotes = S.odds_quotes(s, ids)
        for move in detect_moves(quotes, now, **kw):
            move.lag = lagging_price(quotes, move.market, move.selection, move.prob_now, now)
            rows.append({"fixture": fx, "group": ids, "move": move})
    return sorted(rows, key=lambda r: r["move"].delta, reverse=True)


def record_alerts(s: Session, rows: list[dict], now: datetime | None = None) -> list[tuple[D.PriceAlert, dict]]:
    """Freeze new moves; a selection alerts again only when its move reaches a higher level."""
    now = _utc(now) if now else datetime.now(timezone.utc)
    added = []
    for row in rows:
        fx, move = row["fixture"], row["move"]
        top = s.scalar(select(func.max(D.PriceAlert.level)).where(
            D.PriceAlert.fixture_id.in_(row["group"]), D.PriceAlert.market == move.market,
            D.PriceAlert.selection == move.selection))
        if top is not None and top >= move.level:
            continue
        alert = D.PriceAlert(
            fixture_id=fx.id, market=move.market, selection=move.selection, level=move.level, book=move.book,
            price_before=move.price_before, price_now=move.price_now, prob_before=move.prob_before,
            prob_now=move.prob_now, reference_at=move.reference_at, moved_at=move.moved_at,
            best_price=move.lag[0] if move.lag else None, best_book=move.lag[1] if move.lag else None,
            kickoff=S._utc(fx.kickoff), created_at=now, posted=False, status="pending")
        s.add(alert)
        s.flush()
        added.append((alert, {**row, "previous_level": top}))
    return added


def settle_alerts(s: Session, now: datetime | None = None) -> int:
    """Result and closing line of alerts whose match is over; closing data may improve later."""
    now = _utc(now) if now else datetime.now(timezone.utc)
    settled = 0
    better_close_possible = ((D.PriceAlert.kickoff > now - timedelta(days=10))
                             & (D.PriceAlert.clv_source.is_(None) | (D.PriceAlert.clv_source != "closing_sharp")))
    rows = list(s.scalars(select(D.PriceAlert).where(
        D.PriceAlert.kickoff < now - timedelta(hours=2),
        (D.PriceAlert.status == "pending") | better_close_possible)))
    for alert in rows:
        fx = s.get(D.Fixture, alert.fixture_id)
        ids = S.sibling_ids(s, fx) if fx else [alert.fixture_id]
        if alert.status == "pending":
            records = [r for r in (s.get(D.Fixture, i) for i in ids) if r is not None]
            finished = next((r for r in records if r.status == "FINISHED"
                             and r.home_goals is not None and r.away_goals is not None), None)
            test = TR.TESTS.get((alert.market, alert.selection))
            if finished is not None and test is not None:
                alert.status = "won" if test(finished.home_goals, finished.away_goals) else "lost"
                alert.home_goals, alert.away_goals = finished.home_goals, finished.away_goals
            elif (records and all(r.status in ("CANCELLED", "POSTPONED") for r in records)
                  and now - S._utc(alert.kickoff) > timedelta(days=3)):
                alert.status = "void"
            else:
                continue
            alert.settled_at = now
            settled += 1
        probability, source = TR.closing_line(s, ids, alert.market, alert.selection, alert.kickoff)
        if probability is not None and (alert.clv_source is None or TR.CLV_SOURCE_RANK.get(source or "", 0)
                                        >= TR.CLV_SOURCE_RANK.get(alert.clv_source, 0)):
            alert.closing_probability, alert.clv_source = probability, source
    return settled


def summary(s: Session, days: int | None = 30, now: datetime | None = None) -> dict:
    """How the alerts did: hit rate against the price, continuation to the close, lag value."""
    now = _utc(now) if now else datetime.now(timezone.utc)
    q = select(D.PriceAlert)
    if days:
        q = q.where(D.PriceAlert.created_at >= now - timedelta(days=days))
    alerts = list(s.scalars(q.order_by(D.PriceAlert.created_at.desc())))
    settled = [a for a in alerts if a.status in ("won", "lost")]
    with_close = [a for a in alerts if a.closing_probability is not None]
    lagged = [a for a in with_close if a.best_price]
    wins = sum(a.status == "won" for a in settled)
    out = {
        "days": days, "total": len(alerts), "pending": sum(a.status == "pending" for a in alerts),
        "settled": len(settled), "wins": wins,
        "hit_rate": wins / len(settled) if settled else None,
        "hit_ci": wilson(wins, len(settled)) if settled else (0.0, 0.0),
        "expected": sum(a.prob_now for a in settled) / len(settled) if settled else None,
        "closing_n": len(with_close),
        "continued": (sum(a.closing_probability > a.prob_now + 0.002 for a in with_close)  # type: ignore[operator]
                      / len(with_close)) if with_close else None,
        "held": (sum(a.closing_probability >= a.prob_now - 0.005 for a in with_close)  # type: ignore[operator]
                 / len(with_close)) if with_close else None,
        "avg_after": (sum(a.closing_probability - a.prob_now for a in with_close)  # type: ignore[operator]
                      / len(with_close)) if with_close else None,
        "lag_n": len(lagged),
        "lag_clv": (sum(a.best_price * a.closing_probability - 1 for a in lagged)  # type: ignore[operator]
                    / len(lagged)) if lagged else None,
        "recent": alerts[:8],
    }
    priced = [a for a in settled if a.best_price]
    out["lag_roi"] = (sum((a.best_price - 1) if a.status == "won" else -1.0 for a in priced)  # type: ignore[operator]
                      / len(priced)) if priced else None
    out["lag_settled"] = len(priced)
    return out
