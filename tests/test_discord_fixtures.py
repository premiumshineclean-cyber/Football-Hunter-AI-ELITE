from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from football_hunter import service as S
from football_hunter import discord_bot
from football_hunter.analytics.tickets import Candidate
from football_hunter.data.providers import DataUnavailable, FixtureData
from football_hunter.db.session import session_scope


NOW = datetime(2025, 3, 30, 12, tzinfo=timezone.utc)


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


class Tree:
    def __init__(self):
        self.commands = {}

    def command(self, name, description):
        def register(fn):
            self.commands[name] = fn
            return fn
        return register


class Provider:
    name = "test-provider"
    reliability = 0.8
    last_error = None
    last_success_at = None

    def __init__(self, rows=(), error=None):
        self.rows = rows
        self.error = error

    async def fixtures(self, start, end):
        if self.error:
            raise self.error
        return [r for r in self.rows if start <= r.kickoff < end]

    async def live_fixtures(self):
        if self.error:
            raise self.error
        return [r for r in self.rows if r.status in S.LIVE_STATUSES]


def interaction(user_id=1):
    return SimpleNamespace(user=SimpleNamespace(id=user_id),
                           response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                           followup=SimpleNamespace(send=AsyncMock()))


def setup_bot(monkeypatch, providers):
    monkeypatch.setattr(discord_bot, "datetime", FrozenDateTime)
    monkeypatch.setenv("DISCORD_ALLOWED_USER_IDS", "")
    bot = SimpleNamespace(tree=Tree(), providers=providers, last_window_sync={})

    async def refresh(start, end, live=False):
        with session_scope() as s:
            return await S.sync_fixture_window(s, providers, start, end, live=live)

    bot.refresh_fixtures = refresh
    discord_bot.register_commands(bot)
    return bot


@pytest.mark.parametrize(("now", "expected_start", "expected_end", "hours"), [
    (datetime(2025, 3, 30, 12, tzinfo=timezone.utc),
     datetime(2025, 3, 29, 23, tzinfo=timezone.utc),
     datetime(2025, 3, 30, 22, tzinfo=timezone.utc), 23),
    (datetime(2025, 10, 26, 12, tzinfo=timezone.utc),
     datetime(2025, 10, 25, 22, tzinfo=timezone.utc),
     datetime(2025, 10, 26, 23, tzinfo=timezone.utc), 25),
])
def test_amsterdam_calendar_day_bounds_cover_dst_transitions(now, expected_start, expected_end, hours):
    start, end = S.amsterdam_day_bounds(now)
    assert start == expected_start
    assert end == expected_end
    assert (end - start).total_seconds() == hours * 3600


def test_amsterdam_day_bounds_switch_at_local_midnight():
    before = datetime(2025, 3, 29, 22, 59, tzinfo=timezone.utc)
    after = datetime(2025, 3, 29, 23, 1, tzinfo=timezone.utc)
    assert S.amsterdam_day_bounds(before)[0] == datetime(2025, 3, 28, 23, tzinfo=timezone.utc)
    assert S.amsterdam_day_bounds(after)[0] == datetime(2025, 3, 29, 23, tzinfo=timezone.utc)


def fixture(external_id, kickoff, status="SCHEDULED"):
    return FixtureData("test-provider", external_id, "3", "Third Division",
                       f"Home {external_id}", f"Away {external_id}", kickoff,
                       status, None, None, NOW)


@pytest.mark.parametrize(("command", "wanted", "excluded"), [
    ("today", "Home 1", "Home 2"),
    ("tomorrow", "Home 2", "Home 1"),
    ("live", "Home 3", "Home 1"),
])
async def test_discord_fixture_commands_fetch_separate_windows(monkeypatch, command, wanted, excluded):
    p = Provider([fixture("1", NOW + timedelta(hours=2)),
                  fixture("2", NOW + timedelta(days=1, hours=2)),
                  fixture("3", NOW - timedelta(hours=1), "IN_PLAY")])
    bot = setup_bot(monkeypatch, [p])
    i = interaction()
    await bot.tree.commands[command](i)
    i.response.defer.assert_awaited_once()
    embed = i.followup.send.await_args.kwargs["embed"]
    assert wanted in embed.description and excluded not in embed.description
    assert "Third Division" in embed.description


async def test_provider_failure_is_not_reported_as_no_matches(monkeypatch):
    bot = setup_bot(monkeypatch, [Provider(error=DataUnavailable("المصدر غير متاح"))])
    i = interaction()
    await bot.tree.commands["today"](i)
    text = i.followup.send.await_args.args[0]
    assert "تعذر" in text and "لا توجد مباريات" not in text


async def test_empty_response_and_unconfigured_provider_are_distinct(monkeypatch):
    bot = setup_bot(monkeypatch, [Provider()])
    i = interaction()
    await bot.tree.commands["today"](i)
    assert "لا توجد مباريات" in i.followup.send.await_args.kwargs["embed"].description
    bot.providers = []
    i = interaction()
    await bot.tree.commands["today"](i)
    assert "لم يُضبط" in i.followup.send.await_args.args[0]


async def test_manual_refresh_requires_explicit_allowlist(monkeypatch):
    bot = setup_bot(monkeypatch, [Provider()])
    i = interaction()
    await bot.tree.commands["refresh"](i)
    assert "متاح فقط" in i.response.send_message.await_args.args[0]


async def test_manual_refresh_allowed_id_runs_all_three_windows(monkeypatch):
    p = Provider([fixture("1", NOW + timedelta(hours=2))])
    bot = setup_bot(monkeypatch, [p])
    monkeypatch.setenv("DISCORD_ALLOWED_USER_IDS", "42")
    i = interaction(42)
    await bot.tree.commands["refresh"](i)
    assert all(label in i.followup.send.await_args.args[0] for label in ("اليوم", "الغد", "المباشرة"))


async def test_debugdata_never_displays_provider_key(monkeypatch):
    p = Provider()
    p.api_key = "private-key"
    bot = setup_bot(monkeypatch, [p])
    i = interaction()
    await bot.tree.commands["debugdata"](i)
    text = i.followup.send.await_args.args[0]
    assert "private-key" not in text
    assert "test-provider" in text and "سجلات قاعدة البيانات: 0" in text


def test_identical_cross_provider_matches_are_grouped_without_losing_source_ids():
    from football_hunter.db import models as D
    a = fixture("11", NOW)
    b = FixtureData("second", "22", a.league_code, a.league_name, a.home, a.away,
                    a.kickoff, a.status, None, None, a.fetched_at)
    with session_scope() as s:
        S.upsert_fixtures(s, [a, b])
        rows = S.fixtures_between(s, NOW - timedelta(hours=1), NOW + timedelta(hours=1))
        lines = discord_bot.fixture_lines(rows)
        assert len(lines) == 1 and "second" in lines[0] and "test-provider" in lines[0]
        assert {(r.source, r.external_id) for r in s.query(D.Fixture)} == {
            ("test-provider", "11"), ("second", "22")}


async def test_hunter_without_upcoming_fixtures_is_explicit(monkeypatch):
    tree = setup_bot(monkeypatch, []).tree
    i = interaction()
    await tree.commands["hunter"](i)
    assert "لا توجد مباريات قادمة" in i.followup.send.call_args.args[0]


async def test_hunter_never_ranks_fixtures_without_history(monkeypatch):
    tree = setup_bot(monkeypatch, []).tree
    with session_scope() as s:
        S.upsert_fixtures(s, [fixture("1", NOW + timedelta(hours=3))])
    monkeypatch.setattr(S, "datetime", FrozenDateTime)
    i = interaction()
    await tree.commands["topopportunities"](i)
    assert "لن أخمّن" in i.followup.send.call_args.args[0]


async def test_ticket_returns_research_card_when_bookmaker_odds_are_missing(monkeypatch):
    from types import SimpleNamespace

    bot = setup_bot(monkeypatch, [])
    fx = SimpleNamespace(
        id=101,
        home_team=SimpleNamespace(name="Home FC"),
        away_team=SimpleNamespace(name="Away FC"),
    )
    market = {
        "label": "أكثر من 2.5 هدف",
        "probability": 0.64,
        "interval": (0.48, 0.77),
        "overall": 61,
        "sample": 24,
    }
    item = {"fixture": fx, "analysis": {"reliability": 70}, "market": market}
    monkeypatch.setattr(S, "build_candidates", lambda *args: [])
    monkeypatch.setattr(S, "scan_opportunities", lambda *args, **kwargs: [item])
    monkeypatch.setattr(discord_bot, "statistical_card", lambda scans, size: [item])
    i = interaction()
    await bot.tree.commands["ticket"](i, SimpleNamespace(value="medium", name="متوسط"), 1)
    result = i.followup.send.await_args.args[0]
    assert "بطاقة مراقبة إحصائية" in result
    assert "ليست قسيمة مراهنة" in result
    assert "لا يوجد سعر" in result or "لا تتوفر أسعار" in result


async def test_valuebets_returns_watchlist_instead_of_empty_message(monkeypatch):
    from types import SimpleNamespace

    bot = setup_bot(monkeypatch, [])
    fx = SimpleNamespace(
        id=102,
        home_team=SimpleNamespace(name="Home FC"),
        away_team=SimpleNamespace(name="Away FC"),
    )
    item = {
        "fixture": fx,
        "analysis": {},
        "market": {"label": "تعادل", "probability": 0.31, "overall": 58},
    }
    monkeypatch.setattr(S, "build_candidates", lambda *args: [])
    monkeypatch.setattr(S, "scan_opportunities", lambda *args, **kwargs: [item])
    monkeypatch.setattr(discord_bot, "statistical_card", lambda scans, size: [item])
    i = interaction()
    await bot.tree.commands["valuebets"](i)
    result = i.followup.send.await_args.args[0]
    assert "قائمة مراقبة إحصائية" in result
    assert "لا يوجد سعر موثوق" in result
    assert "ليست Value Bets" in result


async def test_betting_commands_refresh_fixtures_and_odds_on_demand(monkeypatch):
    from unittest.mock import AsyncMock

    bot = setup_bot(monkeypatch, [])
    bot.odds_provider = type("TestOddsProvider", (), {"name": "test-provider"})()
    refresh = AsyncMock(return_value=([], {("test-provider", "1")}))
    bot.refresh_fixtures = refresh
    sync_odds = AsyncMock(return_value=(4, []))
    monkeypatch.setattr(S, "sync_odds", sync_odds)
    errors = await discord_bot.refresh_betting_inputs(bot, days=3)
    refresh.assert_awaited_once()
    sync_odds.assert_awaited_once()
    assert any("4" in message for message in errors)


async def test_smartbuilder_builds_a_fresh_priced_ticket(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    p = Provider([fixture("smart-1", NOW + timedelta(hours=2))])
    bot = setup_bot(monkeypatch, [p])
    with session_scope() as s:
        S.upsert_fixtures(s, [fixture("smart-1", NOW + timedelta(hours=2))])
        fx = S.fixtures_between(s, NOW, NOW + timedelta(days=1))[0]
    candidate = Candidate(
        fixture_id=fx.id, match="Home smart-1 - Away smart-1",
        league="Third Division", market="1X2", selection="home",
        odds=1.8, prob=0.72, data_age_hours=0.2,
        uncertainty=0.02, odds_source="test-bookmaker",
    )
    monkeypatch.setattr(S, "build_candidates", lambda *args, **kwargs: [candidate])
    bot.odds_provider = SimpleNamespace(name="test-odds")
    monkeypatch.setattr(S, "sync_odds", AsyncMock(return_value=(0, [])))
    i = interaction()
    await bot.tree.commands["smartbuilder"](
        i, SimpleNamespace(value="medium", name="متوسط"), 1, 1,
        SimpleNamespace(value="1X2"),
    )
    result = i.followup.send.await_args.args[0]
    assert "Smart Builder" in result
    assert "Home smart-1" in result
    assert "test-bookmaker" in result
    assert "@ 1.80" in result


async def test_smartbuilder_never_invents_a_ticket_when_data_is_missing(monkeypatch):
    from types import SimpleNamespace

    bot = setup_bot(monkeypatch, [])
    monkeypatch.setattr(S, "build_candidates", lambda *args, **kwargs: [])
    monkeypatch.setattr(S, "scan_opportunities", lambda *args, **kwargs: [])
    i = interaction()
    await bot.tree.commands["smartbuilder"](
        i, SimpleNamespace(value="medium", name="متوسط"), 2, 2,
        SimpleNamespace(value="all"),
    )
    result = i.followup.send.await_args.args[0]
    assert "لم أجد بيانات كافية" in result
    assert "لن أخمّن" in result


async def test_help_and_menu_list_smartbuilder_and_registered_extension_commands(monkeypatch):
    bot = setup_bot(monkeypatch, [])
    help_interaction = interaction()
    await bot.tree.commands["help"](help_interaction)
    help_embed = help_interaction.response.send_message.await_args.kwargs["embed"]
    help_text = " ".join(field.value for field in help_embed.fields)
    assert "/smartbuilder" in help_text
    assert "/searchmatch" in help_text
    assert "/uclcards" in help_text

    menu_interaction = interaction()
    await bot.tree.commands["menu"](menu_interaction)
    menu_embed = menu_interaction.response.send_message.await_args.kwargs["embed"]
    menu_text = " ".join(field.value for field in menu_embed.fields)
    assert "/smartbuilder" in menu_text
    assert "/searchmatch" in menu_text
    assert "/uclcards" in menu_text


async def test_elite_ranking_commands_are_registered_and_return_distinct_lists(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from football_hunter.analytics.tickets import Candidate

    bot = setup_bot(monkeypatch, [])
    monkeypatch.setattr(discord_bot, "refresh_betting_inputs", AsyncMock(return_value=[]))
    assert "highestprobability" in bot.tree.commands
    assert "bestvalue" in bot.tree.commands

    fx = SimpleNamespace(
        id=701,
        home_team=SimpleNamespace(name="Home"),
        away_team=SimpleNamespace(name="Away"),
        league=SimpleNamespace(name="League"),
        kickoff=NOW + timedelta(hours=5),
    )
    market = {
        "label": "أكثر من 1.5 هدف",
        "probability": 0.82,
        "interval": (0.68, 0.90),
        "sample": 40,
        "confidence": "قوي",
    }
    scan = {"fixture": fx, "analysis": {"markets": {"over15": market}, "reliability": 85}}
    monkeypatch.setattr(S, "scan_opportunities", lambda *args, **kwargs: [scan])
    i = interaction()
    await bot.tree.commands["highestprobability"](i)
    result = i.followup.send.await_args.args[0]
    assert "Highest Probability" in result and "82%" in result

    candidate = Candidate(
        fixture_id=701, match="Home - Away", league="League",
        market="OU1.5", selection="over", odds=2.0, prob=0.70,
        data_age_hours=0.5, uncertainty=0.02, odds_source="TestBook",
        market_prob=0.60,
    )
    monkeypatch.setattr(S, "build_candidates", lambda *args, **kwargs: [candidate])
    i = interaction()
    await bot.tree.commands["bestvalue"](i)
    result = i.followup.send.await_args.args[0]
    assert "Best Value" in result and "TestBook" in result and "EV تحفظي" in result


async def test_hunter_scan_runs_off_the_event_loop_thread(monkeypatch):
    """The statistical scan fits models; on the event loop it would stall Discord heartbeats."""
    import threading

    tree = setup_bot(monkeypatch, []).tree
    seen = []
    real = S.scan_opportunities
    monkeypatch.setattr(S, "scan_opportunities", lambda *a, **k: seen.append(threading.get_ident()) or real(*a, **k))
    await tree.commands["hunter"](interaction())
    assert seen and seen[0] != threading.get_ident()


@pytest.mark.parametrize("command,args", [
    ("ticket", ("risk", 1)), ("valuebets", ()), ("highestprobability", (None,)), ("bestvalue", (None,)),
])
async def test_candidate_scans_run_off_the_event_loop_thread(monkeypatch, command, args):
    import threading
    from types import SimpleNamespace

    bot = setup_bot(monkeypatch, [])
    seen = []
    monkeypatch.setattr(S, "build_candidates", lambda *a, **k: seen.append(threading.get_ident()) or [])
    monkeypatch.setattr(S, "scan_opportunities", lambda *a, **k: seen.append(threading.get_ident()) or [])
    args = tuple(SimpleNamespace(value="medium", name="متوسط") if a == "risk" else a for a in args)
    await bot.tree.commands[command](interaction(), *args)
    assert seen and threading.get_ident() not in seen
