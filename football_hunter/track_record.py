"""The bot's audited track record.

Every selection the bot publishes (``/strongest``, elite alerts, and the scheduled
journal) is frozen at publication time with its price, then settled automatically
from the final score. Two questions are answered honestly:

* **Did it win money?** Flat one-unit stakes at the published price: hit rate with a
  Wilson interval, profit and ROI.
* **Was it sharp?** Closing-line value (CLV): the published price against the sharp
  no-vig closing probability. Consistently positive CLV is the most reliable early sign
  of a real edge, because it does not depend on the luck of a small number of results.

Nothing is edited after publication; a pick is recorded once per fixture and selection.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from football_hunter import service as S
from football_hunter.analytics import market as MK
from football_hunter.analytics.opportunity import MARKETS, wilson
from football_hunter.db import models as D

TESTS = {(spec.market, spec.selection): spec.test for spec in MARKETS.values()}
MIN_RELIABLE_SAMPLE = 30
STATUS_EMOJI = {"won": "✅", "lost": "❌", "pending": "⏳", "void": "➖"}


def exact_score_test(market: str, selection: str):
    """Settlement test for correct-score picks (market "CS", selection "home-away")."""
    if market != "CS":
        return None
    try:
        h, a = (int(x) for x in selection.split("-"))
    except ValueError:
        return None
    return lambda hg, ag: hg == h and ag == a


def _now(now: datetime | None) -> datetime:
    return S._utc(now) if now else datetime.now(timezone.utc)


def record_picks(s: Session, rows: list[dict], origin: str, mode: str, now: datetime | None = None) -> int:
    """Freeze published selections (one record per fixture and selection, before kickoff only)."""
    now = _now(now)
    added = 0
    for row in rows:
        e, fx = row["evaluation"], row["fixture"]
        kickoff = S._utc(fx.kickoff)
        if kickoff <= now:
            continue
        ids = list(row.get("group") or (fx.id,))
        exists = s.scalar(select(D.TrackedPick.id).where(
            D.TrackedPick.fixture_id.in_(ids), D.TrackedPick.market == e.market,
            D.TrackedPick.selection == e.selection).limit(1))
        if exists:
            continue
        s.add(D.TrackedPick(
            fixture_id=fx.id, origin=origin, mode=mode, market=e.market, selection=e.selection,
            label=str(e.label)[:64], tier=e.tier, score=int(e.score), probability=float(e.probability),
            conservative=float(e.conservative), price=e.price, bookmaker=e.bookmaker,
            conservative_ev=e.conservative_ev, market_probability=e.market_probability,
            kickoff=kickoff, created_at=now, status="pending"))
        s.flush()
        added += 1
    return added


def closing_quotes(s: Session, fixture_ids: list[int]) -> list[MK.Quote]:
    rows = s.execute(
        select(D.OddsHistory, D.Bookmaker.name)
        .join(D.Bookmaker, D.OddsHistory.bookmaker_id == D.Bookmaker.id)
        .where(D.OddsHistory.fixture_id.in_(fixture_ids), D.OddsHistory.source == S.CLOSING_SOURCE)
    ).all()
    return [MK.Quote(book, q.market, q.selection, float(q.odds), S._utc(q.captured_at)) for q, book in rows]


CLV_SOURCE_RANK = {"closing_sharp": 4, "pre_sharp": 3, "closing_avg": 2, "pre_avg": 1}


def closing_line(s: Session, fixture_ids: list[int], market: str, selection: str,
                 kickoff: datetime) -> tuple[float | None, str | None]:
    """No-vig probability at the close, from the best available reference:

    1. sharp closing prices (Pinnacle columns of the season files);
    2. the last sharp line we stored before kickoff (PinnFeed / Pinnacle / exchanges);
    3. closing market averages;
    4. the last pre-kickoff consensus.
    The season files stopped carrying Pinnacle prices in 2025-26, so (2) is usually the reference.
    """
    kickoff = S._utc(kickoff)
    closing = [q for q in closing_quotes(s, fixture_ids) if q.market == market]
    before = [q for q in S.odds_quotes(s, fixture_ids) if q.market == market and q.captured_at <= kickoff]
    sharp_closing = [q for q in closing if MK.is_sharp(q.bookmaker)]
    sharp_before = [q for q in before if MK.is_sharp(q.bookmaker)
                    and q.captured_at >= kickoff - timedelta(hours=6)]
    for quotes, now, age, label in ((sharp_closing, kickoff + timedelta(minutes=1), 6, "closing_sharp"),
                                    (sharp_before, kickoff, 6, "pre_sharp"),
                                    (closing, kickoff + timedelta(minutes=1), 6, "closing_avg"),
                                    (before, kickoff, 12, "pre_avg")):
        if not quotes:
            continue
        probability, _ = MK.market_probability(MK.analyze_market(quotes, now=now, max_age_hours=age), market, selection)
        if probability:
            return probability, label
    return None, None


def _apply_clv(s: Session, pick: D.TrackedPick, ids: list[int]) -> None:
    probability, source = closing_line(s, ids, pick.market, pick.selection, pick.kickoff)
    if probability is None:
        return
    # Never replace a better reference with a worse one (closing averages arrive days later).
    if pick.clv_source and CLV_SOURCE_RANK.get(source or "", 0) < CLV_SOURCE_RANK.get(pick.clv_source, 0):
        return
    pick.closing_probability = probability
    pick.clv_source = source
    pick.clv = pick.price * probability - 1 if pick.price else None


def settle_picks(s: Session, now: datetime | None = None) -> int:
    """Settle finished fixtures; refresh CLV when true closing prices arrive later."""
    now = _now(now)
    settled = 0
    pending = list(s.scalars(select(D.TrackedPick).where(
        D.TrackedPick.status == "pending", D.TrackedPick.kickoff < now - timedelta(hours=2))))
    for pick in pending:
        fx = s.get(D.Fixture, pick.fixture_id)
        ids = S.sibling_ids(s, fx) if fx else [pick.fixture_id]
        records = [r for r in (s.get(D.Fixture, i) for i in ids) if r is not None]
        finished = next((r for r in records if r.status == "FINISHED"
                         and r.home_goals is not None and r.away_goals is not None), None)
        test = TESTS.get((pick.market, pick.selection)) or exact_score_test(pick.market, pick.selection)
        if finished is not None and test is not None:
            won = bool(test(finished.home_goals, finished.away_goals))
            pick.status = "won" if won else "lost"
            pick.home_goals, pick.away_goals = finished.home_goals, finished.away_goals
            pick.profit = (pick.price - 1 if won else -1.0) if pick.price else None
        elif (records and all(r.status in ("CANCELLED", "POSTPONED") for r in records)
              and now - S._utc(pick.kickoff) > timedelta(days=3)):
            pick.status, pick.profit = "void", 0.0 if pick.price else None
        else:
            continue
        pick.settled_at = now
        _apply_clv(s, pick, ids)
        settled += 1
    # True closing prices arrive days later (season files): upgrade earlier estimates.
    for pick in s.scalars(select(D.TrackedPick).where(
            D.TrackedPick.status.in_(("won", "lost")), D.TrackedPick.kickoff > now - timedelta(days=21),
            (D.TrackedPick.clv_source.is_(None)) | (D.TrackedPick.clv_source != "closing_sharp"))):
        fx = s.get(D.Fixture, pick.fixture_id)
        _apply_clv(s, pick, S.sibling_ids(s, fx) if fx else [pick.fixture_id])
    return settled


def _block(picks: list[D.TrackedPick]) -> dict:
    settled = [p for p in picks if p.status in ("won", "lost")]
    wins = sum(p.status == "won" for p in settled)
    priced = [p for p in settled if p.price]
    profit = sum(p.profit or 0.0 for p in priced)
    clvs = [p.clv for p in picks if p.clv is not None]
    lo, hi = wilson(wins, len(settled))
    return {
        "total": len(picks), "settled": len(settled), "wins": wins,
        "pending": sum(p.status == "pending" for p in picks), "void": sum(p.status == "void" for p in picks),
        "hit_rate": wins / len(settled) if settled else None, "hit_ci": (lo, hi),
        "priced": len(priced), "profit": profit if priced else None, "roi": profit / len(priced) if priced else None,
        "avg_odds": sum(p.price for p in priced) / len(priced) if priced else None,
        "clv_n": len(clvs), "avg_clv": sum(clvs) / len(clvs) if clvs else None,
        "clv_positive": sum(c > 0 for c in clvs) / len(clvs) if clvs else None,
    }


def summary(s: Session, days: int | None = 30, now: datetime | None = None, origin: str | None = None) -> dict:
    now = _now(now)
    query = select(D.TrackedPick)
    if days:
        query = query.where(D.TrackedPick.created_at >= now - timedelta(days=days))
    if origin:
        query = query.where(D.TrackedPick.origin == origin)
    picks = list(s.scalars(query.order_by(D.TrackedPick.created_at.desc(), D.TrackedPick.id.desc())))
    out = _block(picks)

    def grouped(key):
        groups: dict[str, list[D.TrackedPick]] = {}
        for p in picks:
            groups.setdefault(key(p) or "—", []).append(p)
        return {k: _block(v) for k, v in groups.items()}

    out["by_tier"] = grouped(lambda p: p.tier or "بدون مستوى")
    out["by_market"] = grouped(lambda p: p.label)
    out["by_mode"] = grouped(lambda p: p.mode)
    recent = []
    for p in picks[:10]:
        fx = s.get(D.Fixture, p.fixture_id)
        recent.append({"match": f"{fx.home_team.name} × {fx.away_team.name}" if fx else f"#{p.fixture_id}",
                       "label": p.label, "price": p.price, "status": p.status, "clv": p.clv,
                       "score": (p.home_goals, p.away_goals) if p.home_goals is not None else None,
                       "tier": p.tier})
    out["recent"] = recent
    out["days"] = days
    out["reliable"] = out["settled"] >= MIN_RELIABLE_SAMPLE
    return out


def summary_line(stats: dict) -> str:
    """One Arabic line for footers."""
    if not stats["total"]:
        return "📒 سجل الأداء يبدأ الآن: كل اختيار يُحفظ بسعره ويُحسم بعد المباراة (/record)"
    parts = [f"📒 آخر {stats['days']} يوماً: {stats['settled']} محسوم"]
    if stats["hit_rate"] is not None:
        parts.append(f"فوز {stats['hit_rate']:.0%}")
    if stats["roi"] is not None:
        parts.append(f"ROI {stats['roi']:+.1%}")
    if stats["avg_clv"] is not None:
        parts.append(f"CLV {stats['avg_clv']:+.1%}")
    if not stats["reliable"]:
        parts.append("عينة صغيرة")
    return " · ".join(parts)
