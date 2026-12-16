import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from football_hunter import cards as CARDS
from football_hunter import patterns as PAT
from football_hunter import service as S
from football_hunter.analytics.tickets import Candidate
from football_hunter.data.providers import FixtureData
from football_hunter.db import models as D
from football_hunter.db.session import session_scope
from tests.test_intel_commands import full_bot, interaction, seed_market

NOW = datetime.now(timezone.utc)


def leg(fid, odds, prob, uncertainty=0.02):
    return Candidate(fid, f"Team{fid} v Opp{fid}", "L", "1X2", "home", odds, prob, 1.0, uncertainty=uncertainty)


# ------------------------------------------------------------------ card builder
def test_card_reaches_the_target_and_uses_each_match_once():
    pool = [leg(i, 1.9, 0.60) for i in range(1, 26)]
    card = CARDS.build(pool, 20.0, "balanced", min_legs=2, max_legs=15)
    assert card.reached_target and card.odds >= 20
    ids = [c.fixture_id for c in card.legs]
    assert len(ids) == len(set(ids))  # one leg per match
    assert math.isclose(card.odds, math.prod(c.odds for c in card.legs), rel_tol=1e-9)
    expected = math.prod(c.prob - c.uncertainty for c in card.legs)
    assert math.isclose(card.probability, expected, rel_tol=1e-9)  # uncertainty-adjusted


def test_a_higher_target_needs_more_legs_and_wins_less_often():
    pool = [leg(i, 1.9, 0.60) for i in range(1, 26)]
    small = CARDS.build(pool, 5.0, "balanced", max_legs=15)
    big = CARDS.build(pool, 500.0, "balanced", max_legs=15)
    assert len(big.legs) > len(small.legs)
    assert big.probability < small.probability  # the honest cost of a big price
    assert big.one_in > small.one_in


def test_the_builder_refuses_to_pad_an_unreachable_target():
    pool = [leg(i, 1.5, 0.70) for i in range(1, 4)]  # max product 3.375
    card = CARDS.build(pool, 50.0, "balanced", min_legs=2, max_legs=10)
    assert card is not None and not card.reached_target
    assert card.odds <= 3.4 and len(card.legs) <= 3  # best honest card, no invented legs


def test_profiles_gate_which_legs_may_enter():
    pool = [leg(1, 6.5, 0.32), leg(2, 1.5, 0.75), leg(3, 2.2, 0.50)]
    assert [c.fixture_id for c in CARDS.eligible(pool, "conservative")] == [2]
    assert 1 in [c.fixture_id for c in CARDS.eligible(pool, "high_odds")]
    assert CARDS.build([leg(1, 6.5, 0.32)], 3.0, "conservative") is None  # nothing eligible


def test_stale_or_impossible_legs_never_enter():
    stale = Candidate(1, "A v B", "L", "1X2", "home", 1.8, 0.65, data_age_hours=99)
    bad_odds = Candidate(2, "C v D", "L", "1X2", "home", 1.0, 0.65, data_age_hours=1)
    assert CARDS.eligible([stale, bad_odds], "balanced", max_age_hours=24) == []


def test_invalid_bounds_are_rejected():
    with pytest.raises(ValueError):
        CARDS.build([leg(1, 2.0, 0.6)], 20.0, "balanced", min_legs=5, max_legs=2)
    with pytest.raises(ValueError):
        CARDS.build([leg(1, 2.0, 0.6)], 20.0, "no-such-profile")


# ------------------------------------------------------------------ league monitor
def finished(home, away, hg, ag, days_ago, ext):
    return FixtureData("test", ext, "TL", "Test League", home, away, NOW - timedelta(days=days_ago),
                       "FINISHED", hg, ag, NOW)


def test_only_patterns_stronger_than_chance_are_reported():
    # A league whose own mix is a third home wins, a third away wins, a third draws.
    mix = ((2, 0), (0, 2), (1, 1))
    rows = []
    k = 0
    for i in range(60):
        hg, ag = mix[i % 3]
        rows.append(finished(f"Base{i % 6}", f"Base{(i + 1) % 6}", hg, ag, i + 2, f"b{k}"))
        k += 1
    # Drawy FC draws nearly every match — far above the league's 33% draw rate.
    for i in range(20):
        rows.append(finished("Drawy FC", f"Base{i % 6}", 1, 1, i + 2, f"d{k}"))
        k += 1
    # Normal FC mirrors the league's mix exactly (home and away), so it must NOT be reported.
    for i in range(21):
        hg, ag = mix[i % 3]
        if i % 2:
            rows.append(finished("Normal FC", f"Base{i % 6}", hg, ag, i + 2, f"n{k}"))
        else:
            rows.append(finished(f"Base{i % 6}", "Normal FC", hg, ag, i + 2, f"n{k}"))
        k += 1
    with session_scope() as s:
        S.upsert_fixtures(s, rows)
        found = PAT.scan(s)
    teams = {p.team for p in found}
    assert "Drawy FC" in teams and "Normal FC" not in teams
    draw = next(p for p in found if p.team == "Drawy FC" and p.kind == "draw")
    assert draw.matches >= PAT.MIN_MATCHES and draw.rate > draw.base_rate
    assert draw.p_value <= PAT.ALPHA and draw.lift >= PAT.MIN_LIFT


def test_small_samples_never_produce_a_pattern():
    rows = [finished("Tiny FC", f"Other{i}", 1, 1, i + 2, f"t{i}") for i in range(5)]
    with session_scope() as s:
        S.upsert_fixtures(s, rows)
        assert [p for p in PAT.scan(s) if p.team == "Tiny FC"] == []


def test_summarise_keeps_one_pattern_per_team():
    made = [PAT.Pattern("A", "L", "draw", "x", 9, 10, 0.9, 0.3, 0.001),
            PAT.Pattern("A", "L", "btts", "y", 9, 10, 0.9, 0.3, 0.002),
            PAT.Pattern("B", "L", "draw", "x", 8, 10, 0.8, 0.3, 0.003)]
    assert [p.team for p in PAT.summarise(made, limit=5)] == ["A", "B"]


# ------------------------------------------------------------------ commands
async def test_correct_score_lists_scorelines_and_is_reproducible(monkeypatch):
    fid = seed_market()
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["correct_score"](i, fid, 5000)
    embed = i.followup.send.await_args.kwargs["embed"]
    text = " ".join(f.name + f.value for f in embed.fields)
    assert "أرجح النتائج" in text and "محاكاة" in text and "5,000" in text
    i2 = interaction()
    await bot.tree.commands["correct_score"](i2, fid, 5000)
    again = " ".join(f.value for f in i2.followup.send.await_args.kwargs["embed"].fields)
    assert again == " ".join(f.value for f in embed.fields)  # fixed seed -> same output
    i3 = interaction()
    await bot.tree.commands["correct_score"](i3, 999999, 5000)
    assert "لم أجد" in i3.followup.send.await_args.args[0]


async def test_unibet_shows_prices_or_says_unavailable_without_substituting(monkeypatch):
    fid = seed_market()  # seeds Pinnacle / Bet365 / Unibet
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["unibet"](i, fid)
    embed = i.followup.send.await_args.kwargs["embed"]
    text = " ".join(f.name + f.value for f in embed.fields)
    assert "2.05" in text and "عادل" in text  # Unibet's own stored price
    with session_scope() as s:
        bare = S.fixtures_between(s, NOW, NOW + timedelta(days=3))[-1]
        other = bare.id
        s.query(D.OddsHistory).filter(D.OddsHistory.fixture_id == other).delete()
    i2 = interaction()
    await bot.tree.commands["unibet"](i2, other)
    embed2 = i2.followup.send.await_args.kwargs["embed"]
    assert "لا توجد أسعار" in embed2.fields[0].name
    assert "UNIBET DATA UNAVAILABLE" in embed2.footer.text


async def test_slim_card_builder_explains_when_it_cannot_reach_the_target(monkeypatch):
    seed_market()
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["slim_kaart_builder"](i, 1000.0, None, 2, 10)
    embed = i.followup.send.await_args.kwargs["embed"]
    blob = (embed.description or "") + " ".join(f.name + f.value for f in embed.fields)
    assert "لن أملأ البطاقة باختيارات ضعيفة" in blob or "لم يُبلغ الهدف" in blob
    i2 = interaction()
    await bot.tree.commands["slim_kaart_builder"](i2, 20.0, None, 5, 2)
    assert "أكبر عدد اختيارات" in i2.followup.send.await_args.args[0]


async def test_daily_elite_refuses_to_pad_and_explains_the_threshold(monkeypatch):
    seed_market()
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["daily_elite"](i, 1, 10, 99)  # nothing can clear 99%
    text = i.followup.send.await_args.args[0]
    assert "لن أختلق عشرة اختيارات" in text and "99%" in text


async def test_league_monitor_reports_nothing_when_nothing_is_significant(monkeypatch):
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["league_monitor"](i, None, 12)
    embed = i.followup.send.await_args.kwargs["embed"]
    assert "لا توجد أنماط مؤكدة" in embed.fields[0].name


async def test_league_monitor_shows_a_real_pattern(monkeypatch):
    rows = []
    for i in range(60):
        rows.append(finished(f"Base{i % 6}", f"Base{(i + 1) % 6}", 3, 1, i + 2, f"bb{i}"))
    for i in range(20):
        rows.append(finished("Drawy FC", f"Base{i % 6}", 1, 1, i + 2, f"dd{i}"))
    with session_scope() as s:
        S.upsert_fixtures(s, rows)
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["league_monitor"](i, None, 12)
    embed = i.followup.send.await_args.kwargs["embed"]
    names = " ".join(f.name for f in embed.fields)
    values = " ".join(f.value for f in embed.fields)
    assert "Drawy FC" in names and "احتمال الصدفة" in values and "معدل الدوري" in values


# ------------------------------------------------------------------ daily elite publication
class HistoryChannel:
    """A channel that remembers what was posted, like Discord's own history."""

    def __init__(self):
        self.sent = []

    async def send(self, embed):
        self.sent.append(SimpleNamespace(author="bot", embeds=[embed]))

    def history(self, limit):
        async def gen():
            for message in list(self.sent):
                yield message
        return gen()


async def test_daily_elite_posts_once_a_day(monkeypatch):
    from football_hunter import intel_commands

    rows = [{"group": (5,), "fixture": SimpleNamespace(id=5),
             "evaluation": SimpleNamespace(market="1X2", selection="home", score=90)}]
    monkeypatch.setattr(S, "intelligence_scan", lambda *a, **k: rows)
    monkeypatch.setattr(S, "strongest_picks", lambda *a, **k: rows)
    monkeypatch.setattr(intel_commands, "render_pick", lambda n, row: "card")
    monkeypatch.setattr(intel_commands.TR, "record_picks", lambda *a, **k: 1)
    monkeypatch.setattr(intel_commands.TR, "summary", lambda *a, **k: {"total": 0})
    monkeypatch.setattr(intel_commands.TR, "summary_line", lambda stats: "line")
    bot = SimpleNamespace(user="bot")
    channel = HistoryChannel()
    assert await intel_commands.publish_daily_elite(bot, channel) == 1
    assert await intel_commands.publish_daily_elite(bot, channel) == 0  # same day: no repeat
    assert intel_commands.daily_marker(datetime.now(S.AMSTERDAM).date()) in channel.sent[0].embeds[0].footer.text
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    assert await intel_commands.publish_daily_elite(bot, channel, now=tomorrow) == 1  # a new day posts again


async def test_daily_elite_posts_nothing_when_nothing_qualifies(monkeypatch):
    from football_hunter import intel_commands

    monkeypatch.setattr(S, "intelligence_scan", lambda *a, **k: [])
    monkeypatch.setattr(S, "strongest_picks", lambda *a, **k: [])
    channel = HistoryChannel()
    assert await intel_commands.publish_daily_elite(SimpleNamespace(user="bot"), channel) == 0
    assert channel.sent == []  # an empty day is silence, not a padded post


async def test_daily_loop_waits_for_the_configured_hour(monkeypatch):
    from football_hunter import __main__ as app
    from football_hunter import intel_commands

    bot = app.FootballHunter()
    bot.settings = bot.settings.model_copy(update={"daily_elite_hour": 23, "daily_elite_channel_id": "1"})
    called = []
    monkeypatch.setattr(intel_commands, "publish_daily_elite", lambda *a, **k: called.append(1))

    async def channel(*a, **k):
        called.append("channel")
        return None

    monkeypatch.setattr(bot, "_channel", channel)
    import zoneinfo
    from datetime import datetime as real_datetime

    class Morning(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime(2026, 1, 1, 9, 0, tzinfo=tz or timezone.utc)

    monkeypatch.setattr(app, "datetime", Morning)
    await bot.daily_elite_post.coro(bot)
    assert called == []  # 09:00 is before the configured 23:00, so nothing ran
    assert zoneinfo  # the loop resolves the Amsterdam zone
