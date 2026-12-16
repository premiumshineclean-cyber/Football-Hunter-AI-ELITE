from datetime import datetime, timedelta, timezone

import httpx
import pytest

from football_hunter import service as S
from football_hunter.analytics.backtest import backtest
from football_hunter.data import football_data_uk as FD
from football_hunter.data.clubelo import ClubElo, parse_fixtures, parse_ratings
from football_hunter.data.news import NewsFeed, classify, parse_rss, trust_for
from football_hunter.data.odds_api import TheOddsAPI, parse_events
from football_hunter.data.providers import DataUnavailable, FixtureData, OddsQuote
from football_hunter.db import models as D
from football_hunter.db.session import session_scope


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def upcoming_day(days=2):
    return (datetime.now(timezone.utc) + timedelta(days=days)).astimezone(FD.LONDON)


# ---------------------------------------------------------------- football-data.co.uk
def fixtures_csv(day):
    return ("﻿Div,Date,Time,HomeTeam,AwayTeam,B365H,B365D,B365A,PSH,PSD,PSA,MaxH,MaxD,MaxA,AvgH,AvgD,AvgA,"
            "B365>2.5,B365<2.5,P>2.5,P<2.5\n"
            f"E0,{day:%d/%m/%Y},15:00,Man United,Chelsea,2.10,3.40,3.60,2.05,3.55,3.75,2.20,3.70,3.90,2.04,3.45,3.62,"
            "1.90,1.95,1.93,1.97\n"
            f"XX9,{day:%d/%m/%Y},15:00,Unknown A,Unknown B,2.0,3.0,4.0,,,,,,,,,,,,,\n"
            f"SP1,{day:%d/%m/%Y},20:00,,Betis,2.0,3.0,4.0,,,,,,,,,,,,,\n")


def season_csv():
    rows = ["Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,PSCH,PSCD,PSCA,AvgCH,AvgCD,AvgCA,PC>2.5,PC<2.5"]
    base = datetime.now(timezone.utc) - timedelta(days=200)
    teams = ["Arsenal", "Chelsea", "Liverpool", "Everton", "Fulham", "Brentford"]
    k = 0
    for day in range(190):
        for j in range(3):
            h, a = teams[(day + j) % 6], teams[(day + j + 1 + j) % 6]
            if h == a:
                continue
            hg, ag = (day * 7 + j) % 4, (day * 3 + j) % 3
            res = "H" if hg > ag else "D" if hg == ag else "A"
            rows.append(f"E0,{(base + timedelta(days=day)):%d/%m/%y},15:00,{h},{a},{hg},{ag},{res},"
                        f"2.20,3.40,3.30,2.15,3.30,3.20,1.95,1.92")
            k += 1
    return "\n".join(rows) + "\n"


async def test_football_data_uk_parses_upcoming_fixtures_and_stamps_prices_with_last_modified():
    day = upcoming_day()
    modified = (datetime.now(timezone.utc) - timedelta(hours=5)).replace(microsecond=0)
    stamp = modified.strftime("%a, %d %b %Y %H:%M:%S GMT")

    def handler(request):
        assert request.url.path == "/fixtures.csv"
        return httpx.Response(200, content=fixtures_csv(day).encode("utf-8"), headers={"last-modified": stamp})

    provider = FD.FootballDataUK("E0,SP1", client=client(handler))
    fixtures, quotes = await provider.upcoming()
    assert [(f.home, f.away, f.league_code, f.status) for f in fixtures] == [("Man United", "Chelsea", "PL", "SCHEDULED")]
    assert fixtures[0].kickoff.astimezone(FD.LONDON).hour == 15
    books = {q.bookmaker for q in quotes}
    assert {"Bet365", "Pinnacle", "Market Max", "Market Average"} <= books
    assert {q.market for q in quotes} == {"1X2", "OU2.5"}
    assert all(q.captured_at == modified for q in quotes)  # the file's age, never "now"


async def test_football_data_uk_results_carry_closing_prices_by_external_id():
    def handler(request):
        if "/mmz4281/" in request.url.path and request.url.path.endswith("/E0.csv"):
            return httpx.Response(200, content=season_csv().encode("cp1252"))
        return httpx.Response(404, text="missing")

    provider = FD.FootballDataUK("E0", client=client(handler), retries=1)
    fixtures, closing, errors = await provider.results(seasons=2)
    assert fixtures and all(f.status == "FINISHED" and f.home_goals is not None for f in fixtures)
    sample = fixtures[0]
    assert {(q.bookmaker, q.market) for q in closing[sample.external_id]} == {
        ("Pinnacle", "1X2"), ("Market Average", "1X2"), ("Pinnacle", "OU2.5")}
    assert all(q.captured_at == q.kickoff for q in closing[sample.external_id])
    assert errors == []  # a missing previous season is not an error for the current one


def test_football_data_uk_dates_and_ids_are_stable():
    assert FD.parse_kickoff("05/12/26", "17:30") == datetime(2026, 12, 5, 17, 30, tzinfo=timezone.utc)
    assert FD.parse_kickoff("05/07/2026", "17:30") == datetime(2026, 7, 5, 16, 30, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        FD.parse_kickoff("2026/31/31")
    ko = datetime(2026, 12, 5, 15, tzinfo=timezone.utc)
    assert FD.external_id("E0", ko, "Man United", "Chelsea") == FD.external_id("E0", ko, "Manchester United FC", "Chelsea FC")
    assert FD.season_code(datetime(2026, 11, 29).date()) == "2627"
    assert FD.season_code(datetime(2027, 3, 1).date()) == "2627"


# ---------------------------------------------------------------- The Odds API
EVENTS = [{
    "id": "e1", "sport_key": "soccer_epl", "commence_time": "2026-12-05T15:00:00Z",
    "home_team": "Manchester United", "away_team": "Chelsea",
    "bookmakers": [
        {"key": "pinnacle", "title": "Pinnacle", "last_update": "2026-12-04T10:00:00Z", "markets": [
            {"key": "h2h", "outcomes": [{"name": "Manchester United", "price": 2.05}, {"name": "Chelsea", "price": 3.7},
                                        {"name": "Draw", "price": 3.5}]},
            {"key": "totals", "outcomes": [{"name": "Over", "price": 1.93, "point": 2.5},
                                           {"name": "Under", "price": 1.97, "point": 2.5}]}]},
        {"key": "unibet", "title": "Unibet", "markets": [
            {"key": "h2h", "outcomes": [{"name": "Manchester United", "price": 2.2}, {"name": "Chelsea", "price": 3.4},
                                        {"name": "Draw", "price": 3.3}]}]},
    ],
}]


def test_odds_api_events_are_parsed_into_multi_bookmaker_quotes():
    quotes = parse_events(EVENTS)
    assert {(q.bookmaker, q.market, q.selection) for q in quotes} >= {
        ("Pinnacle", "1X2", "home"), ("Pinnacle", "1X2", "draw"), ("Unibet", "1X2", "away"), ("Pinnacle", "OU2.5", "over")}
    assert next(q for q in quotes if q.bookmaker == "Pinnacle").captured_at == datetime(2026, 12, 4, 10, tzinfo=timezone.utc)


async def test_odds_api_protects_quota_reserve_and_reports_credentials():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, json=EVENTS, headers={"x-requests-remaining": "10", "x-requests-used": "490"})

    provider = TheOddsAPI("secret", sports="soccer_epl,soccer_spain_la_liga", reserve=50, client=client(handler))
    quotes = await provider.odds()
    assert quotes and provider.remaining == 10
    assert len(calls) == 1  # the second sport is not requested once the reserve is reached
    denied = TheOddsAPI("bad", client=client(lambda r: httpx.Response(401, text="invalid key bad")), retries=1)
    with pytest.raises(DataUnavailable) as err:
        await denied.odds()
    assert err.value.kind == "credentials" and "bad" not in str(err.value).replace("المفتاح", "")


# ---------------------------------------------------------------- ClubElo
ELO_FIXTURES = ("Date,Country,Home,Away,GD<-5,GD=-5,GD=-4,GD=-3,GD=-2,GD=-1,GD=0,GD=1,GD=2,GD=3,GD=4,GD=5,GD>5,"
                "R:0-0,R:1-0,R:0-1,R:1-1,R:2-1,R:2-0\n"
                "2026-12-05,ENG,Man United,Chelsea,0,0.01,0.02,0.04,0.08,0.14,0.26,0.21,0.13,0.06,0.03,0.01,0.01,"
                "0.08,0.15,0.1,0.18,0.25,0.24\n")


def test_clubelo_fixture_probabilities_from_goal_difference_and_scores():
    rows = parse_fixtures(ELO_FIXTURES)
    assert len(rows) == 1
    probs = rows[0].probabilities
    assert probs[("1X2", "home")] == pytest.approx(0.45)
    assert probs[("1X2", "draw")] == pytest.approx(0.26)
    assert probs[("1X2", "home")] + probs[("1X2", "draw")] + probs[("1X2", "away")] == pytest.approx(1.0)
    assert ("OU2.5", "over") in probs and ("BTTS", "yes") in probs
    ratings = parse_ratings("Rank,Club,Country,Level,Elo,From,To\n1,Man City,ENG,1,2050.3,2026-11-01,2026-12-01\n"
                            "2,Real Madrid,ESP,1,2001,2026-11-01,2026-12-01\n,Bad,,,x,,\n")
    assert [r.club for r in ratings] == ["Man City", "Real Madrid"]


# ---------------------------------------------------------------- News RSS
def rss(items, doctype=""):
    body = "".join(f"<item><title>{t} - {src}</title><link>https://{dom}/a{n}</link>"
                   f"<pubDate>{datetime.now(timezone.utc):%a, %d %b %Y %H:%M:%S} GMT</pubDate>"
                   f"<source url=\"https://{dom}\">{src}</source></item>"
                   for n, (t, src, dom) in enumerate(items))
    return f"<?xml version=\"1.0\"?>{doctype}<rss><channel>{body}</channel></rss>"


def test_news_rss_is_classified_weighted_and_deduplicated():
    items = parse_rss(rss([("Arsenal striker ruled out with hamstring injury", "BBC Sport", "bbc.co.uk"),
                           ("Arsenal striker ruled out with hamstring injury", "Copy", "copy.example"),
                           ("Arsenal could reportedly sign winger", "Rumours", "rumours.example")]))
    assert len(items) == 2
    assert items[0].categories == ["injury"] and items[0].trust == pytest.approx(0.95)
    assert items[1].speculative and items[1].score < items[0].score
    assert classify("المدافع يغيب بسبب الإصابة")[0] == ["injury"]
    assert trust_for("sport.unknown.example") < trust_for("www.skysports.com".removeprefix("www."))


def test_news_rss_with_entity_declarations_is_rejected():
    with pytest.raises(ValueError):
        parse_rss(rss([("x", "y", "z.com")], doctype="<!DOCTYPE lolz [<!ENTITY lol \"lol\">]>"))


async def test_news_feed_filters_unrelated_headlines():
    text = rss([("Liverpool defender suspended for derby", "Sky", "skysports.com"),
                ("Tennis star wins title", "Sky", "skysports.com")])
    feed = NewsFeed(client=client(lambda r: httpx.Response(200, text=text)))
    items = await feed.team_news("Liverpool FC")
    assert [i.categories for i in items] == [["suspension"]]


# ---------------------------------------------------------------- Sync into the database
class QuoteProvider:
    name = "multi-book"
    reliability = 0.8

    def __init__(self, quotes):
        self._quotes = quotes

    async def odds(self):
        return self._quotes


def fixture(source, ext, home, away, ko, status="TIMED", hg=None, ag=None, league=("PL", "Premier League")):
    return FixtureData(source, ext, league[0], league[1], home, away, ko, status, hg, ag, datetime.now(timezone.utc))


async def test_odds_sync_matches_spelling_variants_and_attaches_to_every_source_record():
    ko = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=1)
    with session_scope() as s:
        S.upsert_fixtures(s, [fixture("football-data.org", "1", "Manchester United FC", "Chelsea FC", ko),
                              fixture("football-data.co.uk", "E0-x", "Man United", "Chelsea", ko)])
        n, errors = await S.sync_odds(s, QuoteProvider([OddsQuote("Man Utd", "Chelsea", ko, "Pinnacle", "1X2", "home", 2.0),
                                                        OddsQuote("Unknown", "Nobody", ko, "Pinnacle", "1X2", "home", 2.0)]))
        assert errors == [] and n == 2
        assert {row.fixture_id for row in s.query(D.OddsHistory)} == {f.id for f in s.query(D.Fixture)}
        # Both records share one Team row thanks to cross-source identity.
        assert s.query(D.Team).count() == 2


async def test_cross_source_duplicates_are_analysed_and_counted_once():
    base = datetime.now(timezone.utc) - timedelta(days=100)
    teams = ["Arsenal FC", "Chelsea FC", "Liverpool FC", "Everton FC", "Fulham FC", "Brentford FC"]
    history = []
    for k in range(90):
        h, a = teams[k % 6], teams[(k + 1 + k // 6) % 6]
        if h == a:
            continue
        ko = base + timedelta(days=k)
        history.append(fixture("football-data.org", f"o{k}", h, a, ko, "FINISHED", k % 3, k % 2))
        history.append(fixture("football-data.co.uk", f"u{k}", h.replace(" FC", ""), a.replace(" FC", ""),
                               ko, "FINISHED", k % 3, k % 2))
    future = datetime.now(timezone.utc) + timedelta(hours=5)
    with session_scope() as s:
        S.upsert_fixtures(s, history + [fixture("football-data.org", "f1", "Arsenal FC", "Chelsea FC", future),
                                        fixture("football-data.co.uk", "f2", "Arsenal", "Chelsea", future)])
        league_id = s.query(D.League).one().id
        assert len(S.finished_results(s, league_id)) == len(history) // 2
        scans = S.scan_opportunities(s, days=1)
        assert len(scans) == 1 and len(scans[0]["group_ids"]) == 2


async def test_history_with_closing_odds_enables_roi_backtest():
    class HistoryProvider:
        name = "football-data.co.uk"
        reliability = 0.88

        async def results(self, seasons=2):
            provider = FD.FootballDataUK("E0", client=client(
                lambda r: httpx.Response(200, content=season_csv().encode()) if "/2" in r.url.path
                else httpx.Response(404)), retries=1)
            return await provider.results(seasons=1)

    with session_scope() as s:
        count, closing, errors = await S.sync_history_with_closing_odds(s, HistoryProvider())
        # Pinnacle 1X2 (3) + market-average 1X2 (3) + Pinnacle over/under 2.5 (2) per match.
        assert count > 300 and closing == count * 8 and errors == []
        again = await S.sync_history_with_closing_odds(s, HistoryProvider())
        assert again[1] == 0  # closing prices are stored once per fixture
        index = S.closing_odds_index(s)
        report = backtest(S.result_index(s).results, closing_odds=index)
    assert "overall" in report and report["test_matches"] > 0
    assert report["roi"] is None or report["roi"]["overall"]["n"] > 0
    # Closing prices never leak into live candidate building.
    with session_scope() as s:
        assert S.build_candidates(s) == []


async def test_clubelo_probabilities_become_an_independent_fusion_signal():
    ko = datetime.combine((datetime.now(timezone.utc) + timedelta(days=2)).date(), datetime.min.time(),
                          timezone.utc) + timedelta(hours=16)
    text = ELO_FIXTURES.replace("2026-12-05", ko.date().isoformat())
    provider = ClubElo(client=client(lambda r: httpx.Response(200, text=text)))
    with session_scope() as s:
        S.upsert_fixtures(s, [fixture("football-data.org", "e1", "Manchester United FC", "Chelsea FC", ko)])
        n, errors = await S.sync_clubelo(s, provider)
        assert n == 1 and errors == []
        fid = s.query(D.Fixture).one().id
        probs = S.external_probabilities(s, [fid])
        assert probs[("1X2", "home")] == pytest.approx(0.45)


# ---------------------------------------------------------------- Redirects and failure details (production issue)
async def test_empty_redirect_is_reported_with_status_and_target_without_retrying():
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(301, headers={"location": "https://football-data.example/fixtures.csv"})

    from football_hunter.data.providers import FootballDataOrg
    provider = FootballDataOrg("key", client=client(handler), retries=3, backoff=0)
    with pytest.raises(DataUnavailable) as err:
        await provider.fixtures(datetime.now(timezone.utc), datetime.now(timezone.utc))
    assert "HTTP 301 → football-data.example" in str(err.value)
    assert len(calls) == 1  # a redirect is not transient; retrying only wasted time


async def test_transport_errors_are_named_in_the_source_error():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    provider = FD.FootballDataUK("E0", client=client(handler), retries=1)
    with pytest.raises(DataUnavailable) as err:
        await provider.upcoming()
    assert "ConnectError" in str(err.value)


def test_keyless_sources_follow_redirects_but_keyed_apis_never_do():
    from football_hunter.data.odds_sources import PinnFeedOdds
    from football_hunter.data.providers import FootballDataOrg
    for provider in (FD.FootballDataUK("E0"), ClubElo(), NewsFeed()):
        assert provider.client.follow_redirects is True
        assert provider.client.headers["user-agent"].startswith("FootballHunterBot")
    for provider in (FootballDataOrg("k"), PinnFeedOdds("k"), TheOddsAPI("k")):
        assert provider.client.follow_redirects is False


async def test_football_data_uk_reaches_a_moved_file_through_redirects():
    day = upcoming_day()
    seen_agents = []

    def handler(request):
        seen_agents.append(request.headers.get("user-agent"))
        if request.url.host == "www.football-data.co.uk":
            return httpx.Response(301, headers={"location": f"https://football-data.co.uk{request.url.path}"})
        return httpx.Response(200, text=fixtures_csv(day))

    provider = FD.FootballDataUK("E0")
    provider.client = httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                        follow_redirects=provider.client.follow_redirects,
                                        headers=provider.client.headers)
    fixtures, quotes = await provider.upcoming()
    assert len(fixtures) == 1 and quotes
    assert all(agent and agent.startswith("FootballHunterBot") for agent in seen_agents)


async def test_unmatched_odds_events_are_sampled_so_they_can_be_diagnosed():
    """A discarded event is a price we never get; the names must be visible, not silently lost."""
    from datetime import datetime, timedelta, timezone

    from football_hunter.data.providers import FixtureData, OddsQuote

    now = datetime.now(timezone.utc)
    kickoff = now + timedelta(days=1)

    class Provider:
        name = "test-odds"
        reliability = 0.8

        async def odds(self):
            quotes = []
            for n in range(S.UNMATCHED_SAMPLE + 5):   # more unmatched events than we keep
                for sel, price in (("home", 2.0), ("draw", 3.4), ("away", 3.8)):
                    quotes.append(OddsQuote(f"Ghost {n}", f"Phantom {n}", kickoff, "Book", "1X2", sel, price))
            for sel, price in (("home", 1.9), ("draw", 3.5), ("away", 4.0)):
                quotes.append(OddsQuote("Alpha", "Beta", kickoff, "Book", "1X2", sel, price))  # this one matches
            return quotes

    with session_scope() as s:
        S.upsert_fixtures(s, [FixtureData("test", "real", "TL", "Test League", "Alpha", "Beta",
                                          kickoff, "TIMED", None, None, now)])
        provider = Provider()
        stored, errors = await S.sync_odds(s, provider)
    assert stored == 3 and errors == []                      # the matching event was stored
    assert provider.last_unmatched == S.UNMATCHED_SAMPLE + 5  # every miss is counted
    names = provider.last_unmatched_names
    assert len(names) == S.UNMATCHED_SAMPLE                   # the sample is capped
    assert all("Ghost" in n and "Phantom" in n for n in names)
    assert all("×" in n for n in names)                       # readable "home × away (date)"


async def test_odds_match_fixtures_across_the_whole_configured_horizon():
    """Providers quote up to two weeks out; a price whose fixture is not stored yet is lost.

    Production logs showed Chelsea x Liverpool, Lyon x Marseille and Juventus x Monza being
    discarded purely because fixtures were only stored three days ahead.
    """
    from datetime import datetime, timedelta, timezone

    from football_hunter.config import get_settings
    from football_hunter.data.providers import FixtureData, OddsQuote

    now = datetime.now(timezone.utc)
    horizon = get_settings().fixture_window_days
    far = now + timedelta(days=horizon - 1)      # inside the window, well beyond three days

    class Provider:
        name = "test-horizon"
        reliability = 0.8

        async def odds(self):
            return [OddsQuote("Alpha", "Beta", far, "Book", "1X2", sel, price)
                    for sel, price in (("home", 2.0), ("draw", 3.4), ("away", 3.8))]

    with session_scope() as s:
        S.upsert_fixtures(s, [FixtureData("test", "far", "TL", "Test League", "Alpha", "Beta",
                                          far, "TIMED", None, None, now)])
        provider = Provider()
        stored, errors = await S.sync_odds(s, provider)
    assert horizon >= 8, "the fixture window must cover the odds horizon"
    assert stored == 3 and provider.last_unmatched == 0, "a far-out fixture must still take its prices"


async def test_storing_many_quotes_does_not_query_once_per_quote():
    """One query per quote blocked the event loop long enough for Discord to stall."""
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import event

    from football_hunter.data.providers import FixtureData, OddsQuote
    from football_hunter.db import session as dbs

    now = datetime.now(timezone.utc)
    kickoff = now + timedelta(days=2)
    books = [f"Book{n}" for n in range(8)]

    class Provider:
        name = "test-volume"
        reliability = 0.8

        async def odds(self):
            return [OddsQuote("Alpha", "Beta", kickoff, book, "1X2", sel, price)
                    for book in books
                    for sel, price in (("home", 2.0), ("draw", 3.4), ("away", 3.8))]

    with session_scope() as s:
        S.upsert_fixtures(s, [FixtureData("test", "vol", "TL", "Test League", "Alpha", "Beta",
                                          kickoff, "TIMED", None, None, now)])
        s.flush()
        selects = []
        engine = dbs._engine

        def count(conn, cursor, statement, params, context, executemany):
            if statement.lstrip().upper().startswith("SELECT") and "odds_history" in statement.lower():
                selects.append(statement)

        event.listen(engine, "before_cursor_execute", count)
        try:
            stored, errors = await S.sync_odds(s, Provider())
        finally:
            event.remove(engine, "before_cursor_execute", count)

    quotes = len(books) * 3
    assert stored == quotes and errors == []
    # One prefetch, not one lookup per quote.
    assert len(selects) < quotes, f"{len(selects)} odds_history selects for {quotes} quotes"


async def test_a_repeated_sync_still_stores_nothing_new():
    """The cache must not turn a duplicate price into a new row, or movement becomes fiction."""
    from datetime import datetime, timedelta, timezone

    from football_hunter.data.providers import FixtureData, OddsQuote

    now = datetime.now(timezone.utc)
    kickoff = now + timedelta(days=2)

    class Provider:
        name = "test-repeat"
        reliability = 0.8

        async def odds(self):
            return [OddsQuote("Alpha", "Beta", kickoff, "Book", "1X2", sel, price)
                    for sel, price in (("home", 2.0), ("draw", 3.4), ("away", 3.8))]

    with session_scope() as s:
        S.upsert_fixtures(s, [FixtureData("test", "rep", "TL", "Test League", "Alpha", "Beta",
                                          kickoff, "TIMED", None, None, now)])
        first, _ = await S.sync_odds(s, Provider())
        second, _ = await S.sync_odds(s, Provider())
        third, _ = await S.sync_odds(s, Provider())
    assert first == 3 and second == 0 and third == 0

async def test_history_closing_prices_fill_missing_quotes_incrementally():
    kickoff = datetime.now(timezone.utc) - timedelta(days=9)
    external_id = f"partial-{int(kickoff.timestamp())}"

    fixture = FixtureData(
        "football-data.co.uk", external_id, "E0", "Premier League",
        "Alpha", "Beta", kickoff, "FINISHED", 1, 0, kickoff,
    )

    home = OddsQuote("Alpha", "Beta", kickoff, "Pinnacle", "1X2", "home", 2.10, kickoff)
    draw = OddsQuote("Alpha", "Beta", kickoff, "Pinnacle", "1X2", "draw", 3.30, kickoff)
    away = OddsQuote("Alpha", "Beta", kickoff, "Pinnacle", "1X2", "away", 3.60, kickoff)

    class HistoryProvider:
        name = "football-data.co.uk"
        reliability = 0.88

    with session_scope() as s:
        first = await S.sync_history_with_closing_odds(
            s, HistoryProvider(),
            prefetched=([fixture], {external_id: [home]}, []),
        )
        second = await S.sync_history_with_closing_odds(
            s, HistoryProvider(),
            prefetched=([fixture], {external_id: [home, draw, away]}, []),
        )
        third = await S.sync_history_with_closing_odds(
            s, HistoryProvider(),
            prefetched=([fixture], {external_id: [home, draw, away]}, []),
        )

        stored = s.query(D.Fixture).filter_by(
            source="football-data.co.uk", external_id=external_id
        ).one()

        saved = s.query(D.OddsHistory).filter_by(
            fixture_id=stored.id, source=S.CLOSING_SOURCE
        ).all()

        assert len(saved) == 3

    assert first[1] == 1
    assert second[1] == 2
    assert third[1] == 0


# ---------------------------------------------------------------- OpenLigaDB (public, no API key)
async def test_openligadb_parses_finished_and_upcoming_matches():
    from football_hunter.data.providers import OpenLigaDB

    start = datetime.now(timezone.utc) - timedelta(days=1)
    end = datetime.now(timezone.utc) + timedelta(days=5)
    finished_at = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0)
    upcoming_at = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0)

    def match(match_id, kickoff, finished, results=None):
        return {
            "matchID": match_id,
            "matchDateTimeUTC": kickoff.isoformat().replace("+00:00", "Z"),
            "matchIsFinished": finished,
            "matchResults": results or [],
            "leagueShortcut": "bl1",
            "leagueName": "Bundesliga",
            "team1": {"teamName": "Bayern"},
            "team2": {"teamName": "Dortmund"},
        }

    payload = [
        match(101, finished_at, True, [
            {"resultName": "Halbzeit", "pointsTeam1": 1, "pointsTeam2": 0},
            {"resultName": "Endergebnis", "pointsTeam1": 3, "pointsTeam2": 1},
        ]),
        match(102, upcoming_at, False),
    ]

    provider = OpenLigaDB(client=client(lambda r: httpx.Response(200, json=payload)))
    assert provider.configured
    rows = await provider.fixtures(start, end)

    assert len(rows) == 2
    assert rows[0].source == "OpenLigaDB"
    assert rows[0].status == "FINISHED"
    assert (rows[0].home_goals, rows[0].away_goals) == (3, 1)
    assert rows[1].status == "SCHEDULED"
    assert rows[1].home_goals is None and rows[1].away_goals is None


async def test_openligadb_filters_dates_and_rejects_malformed_payload():
    from football_hunter.data.providers import OpenLigaDB

    now = datetime.now(timezone.utc)
    payload = [{
        "matchID": 1,
        "matchDateTimeUTC": (now + timedelta(days=20)).isoformat(),
        "matchIsFinished": False,
        "team1": {"teamName": "A"},
        "team2": {"teamName": "B"},
        "leagueShortcut": "bl1",
        "leagueName": "Bundesliga",
    }]
    provider = OpenLigaDB(client=client(lambda r: httpx.Response(200, json=payload)))
    assert await provider.fixtures(now, now + timedelta(days=2)) == []

    broken = OpenLigaDB(client=client(lambda r: httpx.Response(200, json={"matches": []})))
    with pytest.raises(DataUnavailable):
        await broken.fixtures(now, now + timedelta(days=2))


def test_openligadb_is_a_keyless_redirect_enabled_provider():
    from football_hunter.data.providers import OpenLigaDB

    provider = OpenLigaDB()
    assert provider.configured
    assert provider.client.follow_redirects is True
    assert provider.client.headers["user-agent"].startswith("FootballHunterBot")
    assert provider._season_for(datetime(2026, 12, 1, tzinfo=timezone.utc)) == 2026
    assert provider._season_for(datetime(2026, 3, 1, tzinfo=timezone.utc)) == 2025


@pytest.mark.asyncio
async def test_openligadb_sync_persists_fixtures_without_duplicates():
    from football_hunter.data.providers import OpenLigaDB

    now = datetime.now(timezone.utc).replace(microsecond=0)
    rows = [
        FixtureData(
            "OpenLigaDB", "integration-101", "bl1", "Bundesliga",
            "Bayern", "Dortmund", now - timedelta(days=1),
            "FINISHED", 3, 1, now,
        ),
        FixtureData(
            "OpenLigaDB", "integration-102", "bl1", "Bundesliga",
            "Leipzig", "Mainz", now + timedelta(days=2),
            "SCHEDULED", None, None, now,
        ),
    ]

    class MockOpenLigaDB(OpenLigaDB):
        async def fixtures(self, start, end):
            return rows

    provider = MockOpenLigaDB(
        client=client(lambda r: httpx.Response(200, json=[]))
    )

    with session_scope() as s:
        errors, retrieved = await S.sync_fixture_window(
            s, [provider], now - timedelta(days=2), now + timedelta(days=5)
        )
        assert errors == []
        assert retrieved == {
            ("OpenLigaDB", "integration-101"),
            ("OpenLigaDB", "integration-102"),
        }

    with session_scope() as s:
        saved = s.query(D.Fixture).filter_by(source="OpenLigaDB").all()
        assert len(saved) == 2

        finished = s.query(D.Fixture).filter_by(
            source="OpenLigaDB", external_id="integration-101"
        ).one()
        assert finished.status == "FINISHED"
        assert (finished.home_goals, finished.away_goals) == (3, 1)

        upcoming = s.query(D.Fixture).filter_by(
            source="OpenLigaDB", external_id="integration-102"
        ).one()
        assert upcoming.status == "SCHEDULED"
        assert upcoming.home_goals is None
        assert upcoming.away_goals is None

    with session_scope() as s:
        errors, _ = await S.sync_fixture_window(
            s, [provider], now - timedelta(days=2), now + timedelta(days=5)
        )
        assert errors == []

    with session_scope() as s:
        assert s.query(D.Fixture).filter_by(source="OpenLigaDB").count() == 2
        source = s.query(D.DataSource).filter_by(name="OpenLigaDB").one()
        assert source.successes == 2
        assert source.failures == 0
