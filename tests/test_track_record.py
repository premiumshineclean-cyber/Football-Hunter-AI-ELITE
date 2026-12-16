from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from football_hunter import service as S
from football_hunter import sync as SYNC
from football_hunter import track_record as TR
from football_hunter.analytics import fusion as F
from football_hunter.analytics.market import shin_probabilities
from football_hunter.data.oddspapi import OddsPapi
from football_hunter.data.providers import FixtureData, OddsQuote
from football_hunter.db import models as D
from football_hunter.db.session import session_scope
from tests.test_discord_fixtures import interaction
from tests.test_intel_commands import full_bot, seed_market
from tests.test_oddspapi import Api

NOW = datetime.now(timezone.utc).replace(microsecond=0)
KICKOFF = NOW + timedelta(days=1)


def fixture(ext="1", home="Arsenal FC", away="Chelsea FC", ko=KICKOFF, status="TIMED", hg=None, ag=None, source="x"):
    return FixtureData(source, ext, "PL", "Premier League", home, away, ko, status, hg, ag, NOW)


def evaluation(market="1X2", selection="home", price=2.2, probability=0.5):
    signals = F.build_signals(market_probability=probability, market_kind="sharp", market_quality=80,
                              model_probability=probability + 0.01, form_probability=probability, reliability=80)
    return F.evaluate(market, selection, "فوز صاحب الأرض", signals, reliability=80, price=price,
                      bookmaker="Bet365", market_quality=80)


def pick_row(fx, group=None, **kw):
    return {"fixture": fx, "group": group or (fx.id,), "evaluation": evaluation(**kw)}


# ---------------------------------------------------------------- the duplicate-price fix
class DuplicateFeed:
    name = "dup"
    reliability = 0.8

    async def odds(self):
        return [OddsQuote("Arsenal", "Chelsea", KICKOFF, "BetVictor", "1X2", "home", 2.10),
                OddsQuote("Arsenal", "Chelsea", KICKOFF, "BetVictor", "1X2", "home", 2.05)]


async def test_duplicate_quotes_in_one_batch_no_longer_create_fake_movement():
    with session_scope() as s:
        S.upsert_fixtures(s, [fixture()])
    counts = []
    for _ in range(3):
        with session_scope() as s:
            counts.append((await S.sync_odds(s, DuplicateFeed()))[0])
    assert counts == [1, 0, 0]  # before the fix: [2, 2, 2] — the price flipped on every sync
    with session_scope() as s:
        assert s.query(D.OddsHistory).count() == 1


def test_dedupe_keeps_the_most_recent_quote():
    older = OddsQuote("A", "B", KICKOFF, "Bk", "1X2", "home", 2.0, NOW - timedelta(hours=3))
    newer = OddsQuote("A", "B", KICKOFF, "Bk", "1X2", "home", 1.9, NOW)
    assert S.dedupe_quotes([older, newer]) == [newer]
    assert S.dedupe_quotes([newer, older]) == [newer]


async def test_cached_oddspapi_prices_keep_their_real_fetch_time():
    api = Api()
    p = OddsPapi("key-123", bookmakers="bet365", tournaments="england/premier-league",
                 client=httpx.AsyncClient(transport=httpx.MockTransport(api)))
    p.limiter = None
    first = await p.odds()
    stamp = first[0].captured_at
    second = await p.odds()  # served from cache
    assert second and all(q.captured_at == stamp for q in second)


# ---------------------------------------------------------------- recording
def test_picks_are_frozen_once_per_fixture_and_selection_before_kickoff():
    with session_scope() as s:
        S.upsert_fixtures(s, [fixture("1"), fixture("2", source="y"), fixture("3", home="Fulham FC", ko=NOW - timedelta(hours=1))])
        a, b, started = s.query(D.Fixture).order_by(D.Fixture.id).all()
        assert TR.record_picks(s, [pick_row(a, group=(a.id, b.id))], "strongest", "value", now=NOW) == 1
        # Same selection again (even through the other source's record) is not re-recorded or re-priced.
        assert TR.record_picks(s, [pick_row(b, group=(a.id, b.id), price=2.5)], "auto", "value", now=NOW) == 0
        assert TR.record_picks(s, [pick_row(a, selection="away")], "strongest", "value", now=NOW) == 1
        assert TR.record_picks(s, [pick_row(started)], "strongest", "value", now=NOW) == 0
        picks = s.query(D.TrackedPick).order_by(D.TrackedPick.id).all()
        assert [(p.selection, p.price, p.origin) for p in picks] == [("home", 2.2, "strongest"), ("away", 2.2, "strongest")]


# ---------------------------------------------------------------- settlement, profit and CLV
def settle_case(status="FINISHED", hg=2, ag=1, closing=True, pre=False):
    with session_scope() as s:
        S.upsert_fixtures(s, [fixture()])
        fx = s.query(D.Fixture).one()
        TR.record_picks(s, [pick_row(fx, price=2.2)], "strongest", "value", now=NOW)
        if closing:
            S.upsert_fixtures(s, [fixture("closing-rec", home="Arsenal", away="Chelsea", status="FINISHED",
                                          hg=hg, ag=ag, source="football-data.co.uk")])
            rec = s.query(D.Fixture).filter_by(external_id="closing-rec").one()
            bk = D.Bookmaker(name="Pinnacle")
            s.add(bk)
            s.flush()
            for sel, price in zip(("home", "draw", "away"), (2.0, 3.6, 4.0)):
                s.add(D.OddsHistory(fixture_id=rec.id, bookmaker_id=bk.id, market="1X2", selection=sel, odds=price,
                                    source=S.CLOSING_SOURCE, captured_at=KICKOFF))
        if pre:
            for sel, price in zip(("home", "draw", "away"), (2.1, 3.5, 3.8)):
                S.add_odds(s, fx.id, "1X2", sel, price, bookmaker="Pinnacle", captured_at=KICKOFF - timedelta(hours=1))
        fx.status, fx.home_goals, fx.away_goals = status, hg, ag
        return TR.settle_picks(s, now=KICKOFF + timedelta(hours=3))


def test_win_is_settled_with_profit_and_closing_line_value():
    assert settle_case() == 1
    with session_scope() as s:
        pick = s.query(D.TrackedPick).one()
        fair = shin_probabilities([2.0, 3.6, 4.0])[0][0]
        assert pick.status == "won" and pick.profit == pytest.approx(1.2)
        assert pick.clv_source == "closing_sharp" and pick.clv == pytest.approx(2.2 * fair - 1)


def test_loss_and_pre_kickoff_line_fallback():
    settle_case(hg=0, ag=1, closing=False, pre=True)
    with session_scope() as s:
        pick = s.query(D.TrackedPick).one()
        assert pick.status == "lost" and pick.profit == -1.0
        assert pick.clv_source == "pre_sharp" and pick.clv is not None


def test_unfinished_fixture_stays_pending_and_cancelled_becomes_void():
    with session_scope() as s:
        S.upsert_fixtures(s, [fixture()])
        fx = s.query(D.Fixture).one()
        TR.record_picks(s, [pick_row(fx)], "strongest", "value", now=NOW)
        assert TR.settle_picks(s, now=KICKOFF + timedelta(hours=3)) == 0
        fx.status = "POSTPONED"
        assert TR.settle_picks(s, now=KICKOFF + timedelta(days=4)) == 1
        assert s.query(D.TrackedPick).one().status == "void"


# ---------------------------------------------------------------- reporting
def test_summary_reports_hit_rate_roi_clv_and_small_sample():
    settle_case()
    with session_scope() as s:
        stats = TR.summary(s, 30, now=KICKOFF + timedelta(hours=4))
    assert stats["settled"] == 1 and stats["wins"] == 1 and stats["roi"] == pytest.approx(1.2)
    assert stats["avg_clv"] > 0 and stats["clv_positive"] == 1.0
    assert not stats["reliable"]
    line = TR.summary_line(stats)
    assert "ROI +120.0%" in line and "عينة صغيرة" in line


async def test_record_command_shows_results_and_empty_state(monkeypatch):
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["record"](i, 30)
    assert "لا توجد اختيارات بعد" in i.followup.send.await_args.kwargs["embed"].fields[0].name
    settle_case()
    i = interaction()
    await bot.tree.commands["record"](i, 0)
    embed = i.followup.send.await_args.kwargs["embed"]
    text = " ".join(f.name + f.value for f in embed.fields)
    assert "ROI" in text and "CLV" in text and "✅" in text


async def test_strongest_freezes_what_it_publishes(monkeypatch):
    seed_market()
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["strongest"](i, SimpleNamespace(value="probability"), 2, None, 10)
    embed = i.followup.send.await_args.kwargs["embed"]
    assert "📒" in embed.footer.text
    with session_scope() as s:
        assert s.query(D.TrackedPick).filter_by(origin="strongest", mode="probability").count() >= 1


async def test_scheduled_journal_records_and_settles(monkeypatch):
    with session_scope() as s:
        S.upsert_fixtures(s, [fixture()])
        fx_id = s.query(D.Fixture).one().id

    def fake_scan(session, **kw):
        return [{"fixture": session.get(D.Fixture, fx_id), "group": (fx_id,), "analysis": {}, "market": {},
                 "evaluations": [evaluation()], "prediction": None}]
    monkeypatch.setattr(S, "intelligence_scan", fake_scan)
    lines = await SYNC.journal_and_settle(None)
    assert "اختيار جديد" in lines[0]
    with session_scope() as s:
        assert s.query(D.TrackedPick).filter_by(origin="auto").count() == 1


def test_sharp_pre_kickoff_line_beats_closing_market_average():
    """The season files no longer carry Pinnacle, so the last stored Pinnacle line must win over averages."""
    with session_scope() as s:
        S.upsert_fixtures(s, [fixture()])
        fx = s.query(D.Fixture).one()
        TR.record_picks(s, [pick_row(fx, price=2.2)], "strongest", "value", now=NOW)
        bk = D.Bookmaker(name="Market Average")
        s.add(bk)
        s.flush()
        for sel, price in zip(("home", "draw", "away"), (1.9, 3.4, 4.4)):
            s.add(D.OddsHistory(fixture_id=fx.id, bookmaker_id=bk.id, market="1X2", selection=sel, odds=price,
                                source=S.CLOSING_SOURCE, captured_at=KICKOFF))
            S.add_odds(s, fx.id, "1X2", sel, {"home": 2.1, "draw": 3.5, "away": 3.8}[sel], bookmaker="PinnFeed",
                       captured_at=KICKOFF - timedelta(minutes=30))
        fx.status, fx.home_goals, fx.away_goals = "FINISHED", 1, 0
        TR.settle_picks(s, now=KICKOFF + timedelta(hours=3))
        pick = s.query(D.TrackedPick).one()
        assert pick.clv_source == "pre_sharp"
        assert pick.closing_probability == pytest.approx(shin_probabilities([2.1, 3.5, 3.8])[0][0])


def test_dedupe_keeps_quotes_from_different_tournaments():
    first = OddsQuote("A", "B", KICKOFF, "Bk", "1X2", "home", 2.0,
                      NOW, tournament_id=101)
    second = OddsQuote("A", "B", KICKOFF, "Bk", "1X2", "home", 2.1,
                       NOW, tournament_id=202)
    result = S.dedupe_quotes([first, second])
    assert len(result) == 2
    assert {q.tournament_id for q in result} == {101, 202}
