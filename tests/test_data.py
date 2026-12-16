from datetime import datetime, timedelta, timezone

import httpx
import pytest

from football_hunter import service as S
from football_hunter.data.providers import DataUnavailable, FootballDataOrg
from football_hunter.db import models as D
from football_hunter.db.session import session_scope

NOW = datetime.now(timezone.utc)
MATCH = {"id": 1, "utcDate": "2030-01-01T15:00:00Z", "status": "TIMED", "competition": {"code": "PL", "name": "Premier League"},
         "homeTeam": {"name": "Arsenal FC"}, "awayTeam": {"name": "Chelsea FC"}, "score": {"fullTime": {"home": None, "away": None}}}


def provider(handler, **kw):
    p = FootballDataOrg("key", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), backoff=0, **kw)
    p.limiter.interval = 0
    return p


async def test_fixtures_parsed_and_malformed_skipped():
    p = provider(lambda r: httpx.Response(200, json={"matches": [MATCH, {"id": 2}]}))
    items = await p.fixtures(NOW, NOW)
    assert len(items) == 1 and items[0].home == "Arsenal FC" and items[0].source == "football-data.org"


async def test_malformed_provider_data_is_not_reported_as_empty():
    p = provider(lambda r: httpx.Response(200, json={"matches": [{"id": 2}]}))
    with pytest.raises(DataUnavailable):
        await p.fixtures(NOW, NOW)


async def test_retries_then_succeeds_and_caches():
    calls = []

    def h(r):
        calls.append(1)
        return httpx.Response(500) if len(calls) < 3 else httpx.Response(200, json={"matches": []})

    p = provider(h)
    await p.fixtures(NOW, NOW)
    await p.fixtures(NOW, NOW)
    assert len(calls) == 3  # 2 failures + success, second call cached


async def test_failure_reported_not_fabricated():
    p = provider(lambda r: httpx.Response(503))
    with pytest.raises(DataUnavailable):
        await p.fixtures(NOW, NOW)
    assert p.failures == 1 and p.reliability < p.base_reliability


async def test_missing_key_unavailable():
    with pytest.raises(DataUnavailable):
        await FootballDataOrg("").fixtures(NOW, NOW)


async def test_sync_records_source_failure():
    p = provider(lambda r: httpx.Response(401))
    with session_scope() as s:
        errors = await S.sync_fixtures(s, [p], days_back=1, days_ahead=1)
        assert errors and s.query(D.DataSource).one().failures == 1


@pytest.mark.parametrize(("now", "expected_start", "expected_end"), [
    ("2025-03-30T12:00:00+00:00", "2025-03-29T23:00:00+00:00", "2025-03-30T22:00:00+00:00"),
    ("2025-10-26T12:00:00+00:00", "2025-10-25T22:00:00+00:00", "2025-10-26T23:00:00+00:00"),
    ("2025-01-01T23:30:00+00:00", "2025-01-01T23:00:00+00:00", "2025-01-02T23:00:00+00:00"),
])
def test_amsterdam_day_boundaries(now, expected_start, expected_end):
    start, end = S.amsterdam_day_bounds(datetime.fromisoformat(now))
    assert start == datetime.fromisoformat(expected_start)
    assert end == datetime.fromisoformat(expected_end)
    assert S.amsterdam_day_bounds(datetime.fromisoformat(now), 1)[0] == end


@pytest.mark.parametrize(("status", "kind"), [(401, "credentials"), (403, "credentials_or_coverage"),
                                                (429, "quota"), (503, "unavailable")])
async def test_provider_errors_are_classified_and_do_not_leak_secrets(status, kind, caplog):
    secret = "secret-token"
    p = FootballDataOrg(secret, client=httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(status, text=secret))), retries=1, backoff=0)
    with pytest.raises(DataUnavailable) as exc:
        await p.fixtures(NOW, NOW)
    assert exc.value.kind == kind
    assert secret not in str(exc.value) and secret not in caplog.text


async def test_window_keeps_successful_provider_when_another_fails():
    failed = provider(lambda r: httpx.Response(401), retries=1)
    good = provider(lambda r: httpx.Response(200, json={"matches": [MATCH]}), retries=1)
    good.name = "fallback"
    with session_scope() as s:
        errors, retrieved = await S.sync_fixture_window(s, [failed, good], NOW, NOW + timedelta(days=1))
        assert len(errors) == 1
        assert retrieved == {("fallback", "1")}
        assert s.query(D.Fixture).count() == 1
        assert s.query(D.DataSource).count() == 2


async def test_same_source_fixture_upsert_does_not_duplicate():
    good = provider(lambda r: httpx.Response(200, json={"matches": [MATCH]}))
    with session_scope() as s:
        await S.sync_fixture_window(s, [good], NOW, NOW + timedelta(days=1))
        await S.sync_fixture_window(s, [good], NOW, NOW + timedelta(days=1))
        assert s.query(D.Fixture).count() == 1




def test_record_source_success_clears_stale_error():
    with session_scope() as s:
        row = D.DataSource(
            name="health-test",
            successes=2,
            failures=1,
            last_error="old authentication failure",
        )
        s.add(row)
        s.flush()

        S.record_source(s, "health-test", True, 0.95)

        assert row.successes == 3
        assert row.last_success_at is not None
        assert row.last_error is None


async def test_empty_provider_response_is_success_not_failure():
    class EmptyProvider:
        name = "empty-provider"
        reliability = 0.8

        async def fixtures(self, start, end):
            return []

    with session_scope() as s:
        errors, retrieved = await S.sync_fixture_window(
            s, [EmptyProvider()], NOW, NOW + timedelta(days=1)
        )
        row = s.query(D.DataSource).filter_by(name="empty-provider").one()

        assert errors == []
        assert retrieved == set()
        assert row.successes == 1
        assert row.failures == 0
        assert row.last_status == "success_empty"
        assert row.last_fixture_count == 0
        assert row.last_attempt_at is not None
        assert row.last_success_at is not None


def test_upsert_collapses_identical_duplicate_records():
    from dataclasses import replace
    from football_hunter.data.providers import FixtureData

    first = FixtureData(
        "duplicate-test", "same-id", "TL", "Test League",
        "Alpha", "Beta", NOW, "LIVE", 1, 0, NOW,
    )
    second = replace(first, fetched_at=NOW + timedelta(seconds=5))

    with session_scope() as s:
        assert S.upsert_fixtures(s, [first, second]) == 1
        assert s.query(D.Fixture).filter_by(
            source="duplicate-test", external_id="same-id"
        ).count() == 1


def test_upsert_rejects_conflicting_duplicate_records_in_same_batch():
    from dataclasses import replace
    from football_hunter.data.providers import FixtureData

    first = FixtureData(
        "duplicate-test", "conflict-id", "TL", "Test League",
        "Alpha", "Beta", NOW, "LIVE", 1, 0, NOW,
    )
    conflicting = replace(first, home_goals=2)

    with session_scope() as s:
        assert S.upsert_fixtures(s, [first, conflicting]) == 0
        assert s.query(D.Fixture).filter_by(
            source="duplicate-test", external_id="conflict-id"
        ).count() == 0

def test_historical_results_exclude_future_or_late_fetched_data():
    from football_hunter.data.providers import FixtureData
    before = NOW - timedelta(days=2)
    samples = [
        FixtureData("test", "1", "3", "Division 3", "A", "B", before,
                    "FINISHED", 1, 0, before + timedelta(hours=2)),
        FixtureData("test", "2", "3", "Division 3", "C", "D", before,
                    "FINISHED", 2, 0, NOW + timedelta(hours=1)),
        FixtureData("test", "3", "3", "Division 3", "E", "F", NOW + timedelta(days=1),
                    "FINISHED", 1, 1, before),
    ]
    with session_scope() as s:
        S.upsert_fixtures(s, samples)
        league_id = s.query(D.League).filter_by(code="3").one().id
        assert S.finished_results(s, league_id, as_of=NOW) == [("A", "B", 1, 0)]


async def test_pinnfeed_odds_are_parsed():
    from football_hunter.data.odds_sources import PinnFeedOdds
    payload = {"events": [{
        "home": "Alpha", "away": "Beta", "startTime": "2030-01-01T15:00:00Z",
        "markets": [
            {"type": "moneyline", "outcomes": [
                {"name": "Alpha", "decimal": 1.9},
                {"name": "Draw", "decimal": 3.5},
                {"name": "Beta", "decimal": 4.2},
            ]},
            {"type": "total", "line": 2.5, "outcomes": [
                {"name": "Over", "decimal": 1.95},
                {"name": "Under", "decimal": 1.85},
            ]},
        ],
    }]}
    p = PinnFeedOdds("key", client=httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload))),
        backoff=0)
    quotes = await p.odds()
    assert len(quotes) == 5
    assert quotes[0].market == "1X2" and quotes[0].selection == "home"
    assert quotes[-1].market == "OU2.5" and quotes[-1].selection == "under"


async def test_pinnfeed_odds_sync_matches_football_data_fixtures():
    from football_hunter.data.odds_sources import PinnFeedOdds
    from tests.conftest import make_future
    payload = {"events": [{
        "home": "Alpha", "away": "Beta",
        "startTime": (NOW + timedelta(hours=3)).isoformat(),
        "markets": [{"type": "moneyline", "outcomes": [
            {"name": "Alpha", "decimal": 1.9},
            {"name": "Draw", "decimal": 3.5},
            {"name": "Beta", "decimal": 4.2},
        ]}],
    }]}
    p = PinnFeedOdds("key", client=httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload))),
        backoff=0)
    with session_scope() as s:
        S.upsert_fixtures(s, make_future(NOW))
        n, errors = await S.sync_odds(s, p)
        assert n == 3 and not errors
        assert s.query(D.OddsHistory).count() == 3
        # A repeated poll with unchanged prices must not create fake movement history.
        n, errors = await S.sync_odds(s, p)
        assert n == 0 and not errors
        assert s.query(D.OddsHistory).count() == 3


async def test_pinnfeed_auth_failure_is_reported():
    from football_hunter.data.odds_sources import PinnFeedOdds
    p = PinnFeedOdds("secret", client=httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(401))),
        retries=1, backoff=0)
    with pytest.raises(DataUnavailable) as exc:
        await p.odds()
    assert exc.value.kind == "credentials"
    assert "secret" not in str(exc.value)


def test_sqlite_engine_enables_waiting_and_wal(tmp_path):
    from football_hunter.db import session as db_session

    engine = db_session.init_db(f"sqlite:///{tmp_path / 'lock-test.db'}")
    try:
        with engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar() == 30000
            assert connection.exec_driver_sql("PRAGMA journal_mode").scalar().lower() == "wal"
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    finally:
        engine.dispose()
        db_session._engine = None
        db_session._Session = None


def test_result_index_keeps_earliest_known_duplicate_snapshot():
    from football_hunter.data.providers import FixtureData

    # Anchor kick-off to midday so the +1h duplicate never crosses midnight into another date
    # (the result index deduplicates by calendar day), which made this test flaky near 23:00 UTC.
    kickoff = (NOW - timedelta(days=10)).replace(hour=12, minute=0, second=0, microsecond=0)
    early_fetch = NOW - timedelta(days=2)
    late_fetch = NOW + timedelta(hours=1)
    records = [
        FixtureData("provider-a", "one", "L1", "League", "Alpha", "Beta",
                    kickoff, "FINISHED", 2, 0, early_fetch),
        FixtureData("provider-b", "two", "L1", "League", "Alpha", "Beta",
                    kickoff + timedelta(hours=1), "FINISHED", 0, 1, late_fetch),
    ]
    with session_scope() as s:
        S.upsert_fixtures(s, records)
        index = S.result_index(s)
        alpha_games = index.games("Alpha", NOW)
        assert len(index.results) == 1
        assert len(alpha_games) == 1
        assert alpha_games[0].hg == 2
        assert alpha_games[0].fetched_at == early_fetch


async def test_football_data_skips_fixture_with_null_team_name():
    malformed = {**MATCH, "id": 2, "homeTeam": {"name": None}}
    p = provider(lambda r: httpx.Response(200, json={"matches": [MATCH, malformed]}))
    items = await p.fixtures(NOW, NOW)
    assert len(items) == 1
    assert items[0].home == "Arsenal FC"


async def test_sync_fixture_window_skips_malformed_team_names():
    from football_hunter.data.providers import FixtureData

    class MixedProvider:
        name = "mixed-provider"
        reliability = 0.8

        async def fixtures(self, start, end):
            return [
                FixtureData("mixed-provider", "good", "TL", "Test League", "Alpha", "Beta",
                            NOW + timedelta(hours=2), "TIMED", None, None, NOW),
                FixtureData("mixed-provider", "bad", "TL", "Test League", None, "Gamma",
                            NOW + timedelta(hours=3), "TIMED", None, None, NOW),
            ]

    with session_scope() as s:
        errors, retrieved = await S.sync_fixture_window(
            s, [MixedProvider()], NOW, NOW + timedelta(days=1)
        )
        assert retrieved == {("mixed-provider", "good")}
        assert len(errors) == 1 and "malformed fixture" in errors[0]
        assert s.query(D.Fixture).count() == 1


def test_upsert_fixtures_defensively_ignores_missing_team_names():
    from football_hunter.data.providers import FixtureData

    invalid = FixtureData("test", "bad", "TL", "Test League", None, "Beta",
                          NOW, "TIMED", None, None, NOW)
    with session_scope() as s:
        assert S.upsert_fixtures(s, [invalid]) == 0
        assert s.query(D.Fixture).count() == 0


async def test_football_data_org_splits_a_long_range_into_windows_it_accepts():
    """The API answers a period longer than 10 days with a 400 that fails the whole sync.

    Production hit exactly this: a 11-day window made every fixture sync fail, so no fixture
    was stored and every odds event was then discarded for a fixture that did not exist.
    """
    import httpx

    from football_hunter.data.providers import FootballDataOrg

    windows = []

    def handler(request):
        params = dict(request.url.params)
        windows.append((params["dateFrom"], params["dateTo"]))
        span = (datetime.fromisoformat(params["dateTo"]) - datetime.fromisoformat(params["dateFrom"])).days
        if span >= FootballDataOrg.MAX_WINDOW_DAYS:
            return httpx.Response(400, json={"message": "Specified period must not exceed 10 days.",
                                             "errorCode": 400})
        return httpx.Response(200, json={"matches": [{
            "id": f"m{params['dateFrom']}", "utcDate": params["dateFrom"] + "T15:00:00Z", "status": "TIMED",
            "homeTeam": {"name": "Alpha"}, "awayTeam": {"name": "Beta"},
            "competition": {"code": "PL", "name": "Premier League"}, "score": {"fullTime": {}}}]})

    provider = FootballDataOrg("key", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), retries=1)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    items = await provider.fixtures(start, start + timedelta(days=20))
    assert len(windows) > 1, "a 20-day range must be split"
    assert all((datetime.fromisoformat(b) - datetime.fromisoformat(a)).days < FootballDataOrg.MAX_WINDOW_DAYS
               for a, b in windows), "every window must stay inside the API limit"
    assert items and len({(i.source, i.external_id) for i in items}) == len(items)  # merged, no duplicates
    windows.clear()
    await provider.fixtures(start, start + timedelta(days=3))
    assert len(windows) == 1  # a short range is still one request
