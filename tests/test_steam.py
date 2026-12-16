from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from football_hunter import intel_commands
from football_hunter import service as S
from football_hunter import steam as STEAM
from football_hunter.analytics.market import Quote
from football_hunter.data.news import NewsItem
from football_hunter.data.providers import FixtureData
from football_hunter.db import models as D
from football_hunter.db.session import session_scope
from tests.conftest import make_future, make_history

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def line(book, prices, at, market="1X2", sels=("home", "draw", "away"), jitter_ms=0):
    """One snapshot; each selection stored a few milliseconds apart, like add_odds does."""
    return [Quote(book, market, sel, price, at + timedelta(milliseconds=k * jitter_ms))
            for k, (sel, price) in enumerate(zip(sels, prices))]


# ------------------------------------------------------------------ pure detection
def test_a_sudden_sharp_shortening_is_detected_with_its_size_and_level():
    quotes = (line("Pinnacle", (2.10, 3.40, 3.70), NOW - timedelta(hours=8))
              + line("Pinnacle", (1.80, 3.70, 4.70), NOW - timedelta(minutes=20)))
    moves = STEAM.detect_moves(quotes, NOW)
    assert [(m.market, m.selection) for m in moves] == [("1X2", "home")]  # drifting sides are not steam
    move = moves[0]
    assert move.price_before == 2.10 and move.price_now == 1.80
    assert move.delta >= 0.06 and move.level == 2
    assert move.reference_at == NOW - timedelta(hours=8)


def test_half_written_snapshots_never_look_like_moves():
    # The home price is stored a few ms before draw/away: the mixed state must not count.
    quotes = (line("Pinnacle", (2.10, 3.40, 3.70), NOW - timedelta(hours=3), jitter_ms=5)
              + line("Pinnacle", (1.80, 3.70, 4.70), NOW - timedelta(minutes=10), jitter_ms=5))
    timeline = STEAM.timeline(quotes, "Pinnacle", "1X2")
    assert [prices for _, prices in timeline] == [{"home": 2.10, "draw": 3.40, "away": 3.70},
                                                  {"home": 1.80, "draw": 3.70, "away": 4.70}]


def test_small_old_soft_or_synthetic_moves_are_ignored():
    small = line("Pinnacle", (2.10, 3.40, 3.70), NOW - timedelta(hours=2)) + \
        line("Pinnacle", (2.04, 3.45, 3.80), NOW - timedelta(minutes=5))
    old = line("Pinnacle", (2.10, 3.40, 3.70), NOW - timedelta(hours=8)) + \
        line("Pinnacle", (1.80, 3.70, 4.70), NOW - timedelta(hours=3))
    soft = line("Bet365", (2.10, 3.40, 3.70), NOW - timedelta(hours=2)) + \
        line("Bet365", (1.70, 3.80, 5.00), NOW - timedelta(minutes=5))
    synthetic = line("Market Average", (2.10, 3.40, 3.70), NOW - timedelta(hours=2)) + \
        line("Market Average", (1.70, 3.80, 5.00), NOW - timedelta(minutes=5))
    for quotes in (small, old, soft, synthetic):
        assert STEAM.detect_moves(quotes, NOW) == []
    assert STEAM.detect_moves(old, NOW, fresh_minutes=240)  # visible on demand with a wider window


def test_totals_steam_and_the_lowest_level_in_the_window_is_the_reference():
    sels = ("over", "under")
    quotes = (line("PinnFeed", (2.00, 1.86), NOW - timedelta(hours=5), "OU2.5", sels)
              + line("PinnFeed", (2.08, 1.80), NOW - timedelta(hours=2), "OU2.5", sels)
              + line("PinnFeed", (1.80, 2.08), NOW - timedelta(minutes=15), "OU2.5", sels))
    move = STEAM.detect_moves(quotes, NOW)[0]
    assert (move.market, move.selection, move.price_before) == ("OU2.5", "over", 2.08)


def test_lagging_soft_price_needs_value_against_the_new_line_and_recent_data():
    quotes = [Quote("Bet365", "1X2", "home", 2.05, NOW - timedelta(minutes=30)),
              Quote("Unibet", "1X2", "home", 1.75, NOW - timedelta(minutes=10)),
              Quote("Bwin", "1X2", "home", 2.30, NOW - timedelta(hours=20)),
              Quote("Market Max", "1X2", "home", 2.40, NOW - timedelta(minutes=10))]
    price, book, age = STEAM.lagging_price(quotes, "1X2", "home", 0.53, NOW)
    assert (price, book) == (2.05, "Bet365") and 0.4 < age < 0.6
    assert STEAM.lagging_price(quotes, "1X2", "home", 0.45, NOW) is None  # 2.05 is no longer above the line
    assert STEAM.lagging_price(quotes, "1X2", "home", 0.53, NOW, max_age_hours=0.1) is None  # too old


# ------------------------------------------------------------------ stored prices -> alerts -> audit
def seed_steam(fid=None):
    with session_scope() as s:
        S.upsert_fixtures(s, make_history(160) + make_future())
        fx = S.fixtures_between(s, NOW, NOW + timedelta(days=2))[0]
        for when, prices in ((NOW - timedelta(hours=7), (2.10, 3.40, 3.70)),
                             (NOW - timedelta(minutes=12), (1.80, 3.70, 4.70))):
            for sel, price in zip(("home", "draw", "away"), prices):
                S.add_odds(s, fx.id, "1X2", sel, price, bookmaker="PinnFeed", source="PinnFeed", captured_at=when)
        S.add_odds(s, fx.id, "1X2", "home", 2.05, bookmaker="Bet365", source="x",
                   captured_at=NOW - timedelta(minutes=40))
        return fx.id


def test_alerts_are_recorded_once_per_level_and_settled_with_the_closing_line():
    fid = seed_steam()
    with session_scope() as s:
        rows = STEAM.scan(s, NOW)
        assert rows and rows[0]["fixture"].id == fid and rows[0]["move"].lag[1] == "Bet365"
        assert len(STEAM.record_alerts(s, rows, NOW)) == 1
        assert STEAM.record_alerts(s, STEAM.scan(s, NOW), NOW) == []  # same level: no repeat
        later = NOW + timedelta(minutes=30)
        for sel, price in zip(("home", "draw", "away"), (1.62, 4.00, 5.80)):
            S.add_odds(s, fid, "1X2", sel, price, bookmaker="PinnFeed", source="PinnFeed", captured_at=later)
        escalated = STEAM.record_alerts(s, STEAM.scan(s, later), later)
        assert [a.level for a, _ in escalated] == [3]
        fx = s.get(D.Fixture, fid)
        kickoff = S._utc(fx.kickoff)
        S.upsert_fixtures(s, [FixtureData("test", fx.external_id, "TL", "Test League", fx.home_team.name,
                                          fx.away_team.name, kickoff, "FINISHED", 2, 0, NOW)])
        after = kickoff + timedelta(hours=3)
        assert STEAM.settle_alerts(s, after) == 2
        alerts = list(s.query(D.PriceAlert).order_by(D.PriceAlert.level))
        assert {a.status for a in alerts} == {"won"} and alerts[0].best_book == "Bet365"
        assert alerts[0].closing_probability > alerts[0].prob_now and alerts[0].clv_source == "pre_sharp"
        stats = STEAM.summary(s, 30, after)
        assert stats["total"] == 2 and stats["hit_rate"] == 1.0 and stats["continued"] == 0.5
        assert stats["lag_n"] == 2 and stats["lag_clv"] > 0 and abs(stats["lag_roi"] - 1.05) < 1e-9  # 2.05 lagged twice


def test_sibling_ids_match_cross_source_duplicates_without_lazy_relationships():
    with session_scope() as s:
        kickoff = NOW + timedelta(hours=5)
        items = [
            FixtureData("source-a", "same-a", "TL", "Test League", "Alpha FC", "Beta FC",
                        kickoff, "TIMED", None, None, NOW),
            FixtureData("source-b", "same-b", "TL", "Test League", "Alpha FC", "Beta FC",
                        kickoff + timedelta(minutes=3), "TIMED", None, None, NOW),
            FixtureData("source-c", "other", "TL", "Test League", "Gamma FC", "Delta FC",
                        kickoff + timedelta(minutes=3), "TIMED", None, None, NOW),
        ]
        S.upsert_fixtures(s, items)
        fx = s.query(D.Fixture).filter_by(source="source-a", external_id="same-a").one()
        ids = S.sibling_ids(s, fx)
        assert ids[0] == fx.id
        assert len(ids) == 2
        assert s.query(D.Fixture).filter(D.Fixture.id.in_(ids)).count() == 2


class Channel:
    def __init__(self):
        self.sent = []

    async def send(self, embed):
        self.sent.append(embed)


async def test_publisher_posts_each_alert_once_with_lagging_price_and_news(monkeypatch):
    seed_steam()
    item = NewsItem("Alpha striker ruled out with hamstring injury", "https://bbc.co.uk/x",
                    datetime.now(timezone.utc) - timedelta(hours=2), "BBC", "bbc.co.uk", ["injury"], False, 0.95)

    async def team_news(team, max_age_days=7):
        return [item] if team == "Alpha" else []

    bot = SimpleNamespace(news=SimpleNamespace(configured=True, team_news=team_news))
    channel = Channel()
    assert await intel_commands.publish_steam_alerts(bot, channel) == 1
    assert await intel_commands.publish_steam_alerts(bot, channel) == 0
    text = channel.sent[0].description
    assert "1.80" in text and "Bet365 2.05" in text and "ruled out" in text and "فوز Alpha" in text
    assert "مستمرة" not in channel.sent[0].title  # the first alert of a selection is not an escalation
    assert channel.sent[0].footer.text.startswith("STEAM:")
    with session_scope() as s:
        assert s.query(D.PriceAlert).one().posted


async def test_without_a_channel_alerts_are_still_recorded_for_the_steam_command(monkeypatch):
    from tests.test_intel_commands import full_bot, interaction

    seed_steam()
    assert await intel_commands.publish_steam_alerts(SimpleNamespace(news=None), None) == 0
    with session_scope() as s:
        alert = s.query(D.PriceAlert).one()
        assert not alert.posted
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["steam"](i, 6)
    embed = i.followup.send.await_args.kwargs["embed"]
    text = " ".join(f.name + f.value for f in embed.fields)
    assert "PinnFeed 2.10" in text and "1.80" in text and "التنبيهات: 1" in text


async def test_steam_command_explains_when_nothing_moved(monkeypatch):
    from tests.test_intel_commands import full_bot, interaction

    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["steam"](i, 6)
    text = " ".join(f.value for f in i.followup.send.await_args.kwargs["embed"].fields)
    assert "لا توجد حركات مفاجئة" in text and "لا توجد تنبيهات مسجلة" in text


def test_pinnfeed_prices_of_one_response_share_one_snapshot_time():
    import asyncio

    import httpx

    from football_hunter.data.odds_sources import PinnFeedOdds

    payload = {"events": [{"home": "Alpha", "away": "Beta", "startTime": "2030-01-01T15:00:00Z", "markets": [
        {"type": "moneyline", "outcomes": [{"name": "Alpha", "decimal": 2.0}, {"name": "Draw", "decimal": 3.4},
                                           {"name": "Beta", "decimal": 3.9}]},
        {"type": "total", "line": 2.5, "outcomes": [{"name": "Over", "decimal": 1.9}, {"name": "Under", "decimal": 1.95}]}]}]}
    provider = PinnFeedOdds("key", client=httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=payload))))
    quotes = asyncio.run(provider.odds())
    assert len(quotes) == 5 and len({q.captured_at for q in quotes}) == 1 and quotes[0].captured_at is not None
    assert provider.live_sharp


async def test_watch_loop_polls_only_the_live_sharp_feed_then_publishes(monkeypatch):
    from football_hunter import __main__ as app

    bot = app.FootballHunter()
    bot.settings = bot.settings.model_copy(update={"steam_enabled": True})
    polled, published = [], []
    sharp = SimpleNamespace(name="PinnFeed", live_sharp=True)
    soft = SimpleNamespace(name="The Odds API")
    bot.odds_providers = [soft, sharp]

    async def fake_sync(session, provider):
        polled.append(provider.name)
        return 3, []

    async def fake_publish(b, channel):
        published.append(channel)
        return 0

    monkeypatch.setattr(app.S, "sync_odds", fake_sync)
    monkeypatch.setattr(intel_commands, "publish_steam_alerts", fake_publish)
    await bot.steam_watch.coro(bot)
    assert polled == ["PinnFeed"] and published == [None]  # no channel configured: record only
    bot.settings = bot.settings.model_copy(update={"steam_enabled": False})
    await bot.steam_watch.coro(bot)
    assert polled == ["PinnFeed"]


def test_fixture_grouping_and_siblings_respect_competition_across_sources():
    with session_scope() as s:
        kickoff = NOW + timedelta(hours=8)
        items = [
            FixtureData("league-source-a", "league-a", "LEAGUE-A", "Premier League",
                        "Alpha FC", "Beta FC", kickoff, "TIMED", None, None, NOW),
            FixtureData("league-source-b", "league-b", "LEAGUE-B", "Premier League",
                        "Alpha FC", "Beta FC", kickoff + timedelta(minutes=4),
                        "TIMED", None, None, NOW),
            FixtureData("cup-source", "cup-a", "CUP-A", "National Cup",
                        "Alpha FC", "Beta FC", kickoff + timedelta(minutes=5),
                        "TIMED", None, None, NOW),
        ]
        S.upsert_fixtures(s, items)

        rows = list(s.query(D.Fixture).filter(
            D.Fixture.source.in_(["league-source-a", "league-source-b", "cup-source"])
        ).all())

        groups = S.group_fixtures(rows)
        assert sorted(len(group) for group in groups) == [1, 2]

        league_fixture = next(f for f in rows if f.source == "league-source-a")
        sibling_ids = S.sibling_ids(s, league_fixture)
        assert len(sibling_ids) == 2
        assert league_fixture.id in sibling_ids
        assert all(s.get(D.Fixture, fid).league.name == "Premier League"
                   for fid in sibling_ids)
