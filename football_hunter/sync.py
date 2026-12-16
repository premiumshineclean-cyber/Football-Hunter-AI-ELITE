"""Orchestrated synchronisation of every configured source.

Each source runs in its own short transaction and its failure is reported, never
hidden, so one broken provider cannot block the others.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from football_hunter import service as S
from football_hunter import steam as STEAM
from football_hunter import track_record as TR
from football_hunter.config import get_settings
from football_hunter.data.football_data_uk import FootballDataUK
from football_hunter.db.session import session_scope

log = logging.getLogger("football_hunter.sync")


@asynccontextmanager
async def _locked(bot):
    lock = getattr(bot, "sync_lock", None)
    if lock is None:
        yield
    else:
        async with lock:
            yield


async def sync_odds_all(bot) -> list[str]:
    lines = []
    for provider in getattr(bot, "odds_providers", None) or []:
        try:
            async with _locked(bot):
                with session_scope() as session:
                    count, errors = await S.sync_odds(session, provider)
            unmatched = getattr(provider, "last_unmatched", 0) or 0
            sample = getattr(provider, "last_unmatched_names", None)
            if sample:  # logged so a discarded price can be traced to a name, not just a count
                log.info("%s: unmatched sample — %s", provider.name, " | ".join(sample[:4]))
            lines.append(f"💹 {provider.name}: {count} سعر جديد" + (f" · {unmatched} حدث بلا مطابقة" if unmatched else "")
                         + (" · " + "؛ ".join(errors) if errors else ""))
        except Exception as exc:  # pragma: no cover - defensive: keep other providers running
            log.exception("odds sync failed for %s", provider.name)
            lines.append(f"💹 {provider.name}: فشل ({type(exc).__name__})")
    return lines


async def sync_elo(bot) -> list[str]:
    provider = getattr(bot, "clubelo", None)
    if provider is None or not provider.configured:
        return []
    try:
        async with _locked(bot):
            with session_scope() as session:
                count, errors = await S.sync_clubelo(session, provider)
        return [f"📐 ClubElo: {count} مباراة حصلت على احتمالات Elo" + (" · " + "؛ ".join(errors) if errors else "")]
    except Exception as exc:  # pragma: no cover
        log.exception("ClubElo sync failed")
        return [f"📐 ClubElo: فشل ({type(exc).__name__})"]


async def sync_history(bot, seasons: int = 2) -> list[str]:
    lines = []
    for provider in getattr(bot, "providers", None) or []:
        if not isinstance(provider, FootballDataUK):
            continue
        try:
            try:
                data = await provider.results(seasons=seasons)  # slow download happens outside the lock
            except S.DataUnavailable as exc:
                lines.append(f"📚 {provider.name}: {exc}")
                continue
            async with _locked(bot):
                with session_scope() as session:
                    count, closing, errors = await S.sync_history_with_closing_odds(session, provider, seasons,
                                                                                   prefetched=data)
            lines.append(f"📚 {provider.name}: {count} نتيجة · {closing} سعر إغلاق جديد"
                         + (f" · تحذيرات: {len(errors)}" if errors else ""))
        except Exception as exc:  # pragma: no cover
            log.exception("history sync failed")
            lines.append(f"📚 {provider.name}: فشل ({type(exc).__name__})")
    return lines


async def sync_upcoming(bot, days: int | None = None) -> list[str]:
    refresh = getattr(bot, "refresh_fixtures", None)
    if refresh is None or not getattr(bot, "providers", None):
        return ["⚽ لا يوجد مصدر مباريات مضبوط"]
    days = days if days is not None else get_settings().fixture_window_days
    now = datetime.now(timezone.utc)
    errors, retrieved = await refresh(now - timedelta(days=1), now + timedelta(days=days))
    return [f"⚽ المباريات: {len(retrieved)} سجل" + (" · " + "؛ ".join(errors[:3]) if errors else "")]


def _journal_and_settle_sync(cfg) -> list[str]:
    """Run the CPU/SQLAlchemy-heavy journal pass outside Discord's asyncio loop."""
    with session_scope() as session:
        rows = S.intelligence_scan(session, days=2, max_age_hours=cfg.max_data_age_hours)
        added = 0
        for mode in ("balanced", "value"):
            picks = S.strongest_picks(rows, mode, 10, min_reliability_score=cfg.strongest_min_score,
                                      min_conservative_ev=cfg.strongest_min_conservative_ev,
                                      min_conservative_probability=cfg.strongest_min_probability)
            added += TR.record_picks(session, picks, "auto", mode)
        settled = TR.settle_picks(session)
        steam_settled = STEAM.settle_alerts(session)
    return [f"📒 سجل الأداء: {added} اختيار جديد · {settled} محسوم"
            + (f" · تنبيهات حركة السعر المحسومة: {steam_settled}" if steam_settled else "")]


async def journal_and_settle(bot=None) -> list[str]:
    """Record and settle picks without blocking Discord's heartbeat."""
    cfg = get_settings()
    async with _locked(bot):
        return await asyncio.to_thread(_journal_and_settle_sync, cfg)


async def full_sync(bot, history: bool = True) -> list[str]:
    """Fixtures, history with closing prices, odds from every provider, Elo, then settlement."""
    lines = await sync_upcoming(bot)
    if history:
        lines += await sync_history(bot, getattr(getattr(bot, "settings", None), "football_data_uk_history_seasons", 2))
    lines += await sync_odds_all(bot)
    lines += await sync_elo(bot)
    with session_scope() as session:
        settled = S.evaluate_predictions(session)
    lines.append(f"✅ تسوية التوقعات المنتهية: {settled}")
    lines += await journal_and_settle(bot)
    return lines
