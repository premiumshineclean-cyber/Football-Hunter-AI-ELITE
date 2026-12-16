"""OddsPapi adapter tests built on the response shapes in the official v4 documentation."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from football_hunter import service as S
from football_hunter.data.oddspapi import OddsPapi, market_map, parse_odds
from football_hunter.data.providers import DataUnavailable, FixtureData
from football_hunter.db import models as D
from football_hunter.db.session import session_scope

KICKOFF = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0)
MARKETS = [  # /v4/markets (documented examples plus a goal line, a whole line and a corners total)
    {"marketId": 101, "marketName": "Full Time Result", "playerProp": False, "sportId": 10, "handicap": 0,
     "period": "fulltime", "marketType": "1x2",
     "outcomes": [{"outcomeId": 101, "outcomeName": "1"}, {"outcomeId": 102, "outcomeName": "X"},
                  {"outcomeId": 103, "outcomeName": "2"}]},
    {"marketId": 104, "marketName": "Both Teams To Score", "playerProp": False, "sportId": 10, "handicap": 0,
     "period": "fulltime", "marketType": "totals",
     "outcomes": [{"outcomeId": 104, "outcomeName": "Yes"}, {"outcomeId": 105, "outcomeName": "No"}]},
    {"marketId": 1010, "marketName": "Over Under Full Time", "playerProp": False, "sportId": 10, "handicap": 2.5,
     "period": "fulltime", "marketType": "totals",
     "outcomes": [{"outcomeId": 1010, "outcomeName": "Over"}, {"outcomeId": 1011, "outcomeName": "Under"}]},
    {"marketId": 1020, "marketName": "Over Under Full Time", "playerProp": False, "sportId": 10, "handicap": 2,
     "period": "fulltime", "marketType": "totals",
     "outcomes": [{"outcomeId": 1020, "outcomeName": "Over"}, {"outcomeId": 1021, "outcomeName": "Under"}]},
    {"marketId": 10767, "marketName": "Corners", "playerProp": False, "sportId": 10, "handicap": 9.5,
     "period": "fulltime", "marketType": "totals-corners",
     "outcomes": [{"outcomeId": 10767, "outcomeName": "Over"}, {"outcomeId": 10768, "outcomeName": "Under"}]},
    {"marketId": 113, "marketName": "Basketball 1x2", "playerProp": False, "sportId": 11, "handicap": 0,
     "period": "fulltime", "marketType": "1x2",
     "outcomes": [{"outcomeId": 113, "outcomeName": "1"}, {"outcomeId": 114, "outcomeName": "X"},
                  {"outcomeId": 115, "outcomeName": "2"}]},
]


def player(price, active=True):
    return {"players": {"0": {"active": active, "price": price, "changedAt": "2026-01-01T00:00:00Z"}}}


def fixture(book_active=True, suspended=False, names=False):
    row = {"fixtureId": "id1", "participant1Id": 35, "participant2Id": 34, "sportId": 10, "tournamentId": 17,
           "statusId": 0, "startTime": KICKOFF.isoformat().replace("+00:00", "Z"),
           "bookmakerOdds": {"bet365": {
               "bookmakerIsActive": book_active, "suspended": suspended, "markets": {
                   "101": {"marketActive": True, "outcomes": {"101": player(2.1), "102": player(3.4),
                                                              "103": player(3.5)}},
                   "1010": {"marketActive": True, "outcomes": {"1010": player(1.9), "1011": player(1.95, False)}},
                   "10767": {"marketActive": True, "outcomes": {"10767": player(1.8), "10768": player(2.0)}},
                   "999999": {"marketActive": True, "outcomes": {"1": player(5.0)}}}}}}
    if names:
        row.update(participant1Name="Liverpool FC", participant2Name="Manchester United")
    return row


def test_market_map_keeps_only_full_time_goal_markets_from_definitions():
    mapping = market_map(MARKETS)
    assert mapping[101] == ("1X2", {101: "home", 102: "draw", 103: "away"})
    assert mapping[104] == ("BTTS", {104: "yes", 105: "no"})  # documented with marketType "totals"
    assert mapping[1010] == ("OU2.5", {1010: "over", 1011: "under"})
    assert 1020 not in mapping  # whole lines can push; not modelled
    assert 10767 not in mapping and 113 not in mapping  # corners / other sports


def test_parse_odds_follows_documented_path_and_skips_stale_or_inactive_prices():
    mapping = market_map(MARKETS)
    quotes = parse_odds([fixture()], mapping, {"35": "Liverpool FC", "34": "Manchester United"})
    assert {(q.bookmaker, q.market, q.selection, q.odds) for q in quotes} == {
        ("Bet365", "1X2", "home", 2.1), ("Bet365", "1X2", "draw", 3.4), ("Bet365", "1X2", "away", 3.5),
        ("Bet365", "OU2.5", "over", 1.9)}  # inactive "under" and unknown/corner markets are left out
    assert all(q.home == "Liverpool FC" and q.kickoff == KICKOFF for q in quotes)
    assert parse_odds([fixture(book_active=False)], mapping, {"35": "A", "34": "B"}) == []
    assert parse_odds([fixture(suspended=True)], mapping, {"35": "A", "34": "B"}) == []
    # Names inline in the response (single-event endpoint) are used when present.
    assert parse_odds(fixture(names=True), mapping, {})[0].away == "Manchester United"
    # Without a resolvable team name a fixture is skipped rather than guessed.
    assert parse_odds([fixture()], mapping, {}) == []


class Api:
    """Mock of the documented endpoints; records every billable call."""

    def __init__(self, request_limit=250, request_count=0, odds_status=200):
        self.calls = []
        self.request_limit, self.request_count, self.odds_status = request_limit, request_count, odds_status

    def __call__(self, request):
        path = request.url.path.rsplit("/", 1)[-1]
        assert request.url.params["apiKey"] == "key-123"
        self.calls.append((path, dict(request.url.params)))
        if path == "account":
            return httpx.Response(200, json={"subscriptions": [{"is_active": True, "request_limit": self.request_limit,
                                                                "request_count": self.request_count}]})
        if path == "markets":
            return httpx.Response(200, json=MARKETS)
        if path == "tournaments":
            return httpx.Response(200, json=[
                {"tournamentId": 17, "tournamentSlug": "premier-league", "categorySlug": "england"},
                {"tournamentId": 8, "tournamentSlug": "laliga", "categorySlug": "spain"},
                {"tournamentId": 99, "tournamentSlug": "serie-a", "categorySlug": "brazil"},
                {"tournamentId": 23, "tournamentSlug": "serie-a", "categorySlug": "italy"}])
        if path == "participants":
            return httpx.Response(200, json={"35": "Liverpool FC", "34": "Manchester United"})
        if path == "odds-by-tournaments":
            if self.odds_status != 200:
                return httpx.Response(self.odds_status, json={"error": {"code": "REQUEST_LIMIT_EXCEEDED",
                                                                        "message": "Request limit exceeded"}})
            return httpx.Response(200, json=[fixture()])
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})


def provider(api, **kw):
    kw.setdefault("tournaments", "england/premier-league,spain/laliga,italy/serie-a")
    p = OddsPapi("key-123", client=httpx.AsyncClient(transport=httpx.MockTransport(api)), **kw)
    p.limiter = None  # the real 1-second spacing is not needed against a mock
    return p


def billable(api):
    return [path for path, _ in api.calls if path != "account"]


async def test_one_request_per_bookmaker_and_cached_until_the_interval():
    api = Api()
    p = provider(api, bookmakers="bet365,1xbet")
    quotes = await p.odds()
    assert quotes and p.remaining == 250
    odds_calls = [params for path, params in api.calls if path == "odds-by-tournaments"]
    assert [c["bookmaker"] for c in odds_calls] == ["bet365", "1xbet"]
    assert odds_calls[0]["tournamentIds"] == "17,8,23"  # Italy's Serie A, not Brazil's
    assert sorted(billable(api)) == ["markets", "odds-by-tournaments", "odds-by-tournaments", "participants",
                                     "tournaments"]
    await p.odds()
    assert len(billable(api)) == 5  # second refresh inside the interval spends nothing


async def test_quota_reserve_stops_refresh_before_spending():
    api = Api(request_limit=250, request_count=240)
    p = provider(api, bookmakers="bet365,1xbet,sbobet", reserve=20)
    with pytest.raises(DataUnavailable) as err:
        await p.odds()
    assert err.value.kind == "quota" and "10" in str(err.value)
    assert "odds-by-tournaments" not in billable(api)


async def test_exhausted_quota_is_reported_once_without_retrying():
    api = Api(odds_status=429)
    p = provider(api, bookmakers="bet365,1xbet")
    with pytest.raises(DataUnavailable) as err:
        await p.odds()
    assert err.value.kind == "quota"
    assert billable(api).count("odds-by-tournaments") == 1  # stops at the first exhausted-quota answer


async def test_invalid_key_is_reported_as_credentials():
    def handler(request):
        return httpx.Response(401, json={"error": {"code": "INVALID_API_KEY", "message": "Invalid API key"}})
    p = OddsPapi("bad-key", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    p.limiter = None
    with pytest.raises(DataUnavailable) as err:
        await p.odds()
    assert err.value.kind == "credentials" and "bad-key" not in str(err.value)


async def test_oddspapi_quotes_reach_stored_fixtures_through_team_identity():
    api = Api()
    with session_scope() as s:
        S.upsert_fixtures(s, [FixtureData("football-data.org", "1", "PL", "Premier League", "Liverpool FC",
                                          "Manchester United FC", KICKOFF, "TIMED", None, None,
                                          datetime.now(timezone.utc))])
        n, errors = await S.sync_odds(s, provider(api, bookmakers="bet365"))
        assert errors == [] and n == 4
        books = {name for (name,) in s.query(D.Bookmaker.name)}
        assert books == {"Bet365"}


def test_oddspapi_is_built_only_with_a_key():
    from types import SimpleNamespace

    from football_hunter.data.providers import build_odds_providers
    base = dict(pinnfeed_key="", odds_api_key="", football_data_uk_enabled=False, oddspapi_bookmakers="bet365",
                oddspapi_tournaments="england/premier-league", oddspapi_min_interval_hours=12, oddspapi_reserve=20)
    assert [p.name for p in build_odds_providers(SimpleNamespace(oddspapi_key="", **base))] == []
    assert [p.name for p in build_odds_providers(SimpleNamespace(oddspapi_key="k", **base))] == ["OddsPapi"]
