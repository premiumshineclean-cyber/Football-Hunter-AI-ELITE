import httpx

from football_hunter.data.live_providers import APIFootball, Sportmonks


def make_provider(cls, handler, key="test-key"):
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    )
    provider = cls(key, client=client, retries=1, backoff=0)
    provider.limiter.interval = 0
    return provider


async def test_api_football_live_fixture_parsing():
    payload = {
        "errors": [],
        "response": [{
            "fixture": {
                "id": 123,
                "date": "2026-12-11T19:00:00+00:00",
                "status": {"short": "1H"},
            },
            "teams": {
                "home": {"name": "Arsenal"},
                "away": {"name": "Chelsea"},
            },
            "league": {"id": 39, "name": "Premier League"},
            "goals": {"home": 1, "away": 0},
        }],
    }

    def handler(request):
        assert request.url.params["live"] == "all"
        assert request.headers["x-apisports-key"] == "test-key"
        return httpx.Response(200, json=payload)

    provider = make_provider(APIFootball, handler)
    items = await provider.live_fixtures()

    assert len(items) == 1
    match = items[0]
    assert match.home == "Arsenal"
    assert match.away == "Chelsea"
    assert match.home_goals == 1
    assert match.away_goals == 0
    assert match.status == "IN_PLAY"
    assert match.source == "API-Football"


async def test_sportmonks_live_fixture_parsing():
    payload = {
        "data": [{
            "id": 456,
            "starting_at": "2026-12-11T19:00:00+00:00",
            "participants": [
                {"id": 10, "name": "Liverpool",
                 "meta": {"location": "home"}},
                {"id": 20, "name": "Manchester City",
                 "meta": {"location": "away"}},
            ],
            "state": {"name": "1st Half"},
            "scores": [
                {"participant_id": 10, "description": "CURRENT",
                 "score": {"goals": 2}},
                {"participant_id": 20, "description": "CURRENT",
                 "score": {"goals": 1}},
            ],
            "league": {"id": 8, "name": "Premier League"},
        }]
    }

    def handler(request):
        assert request.headers["Authorization"] == "test-key"
        assert "participants" in request.url.params["include"]
        return httpx.Response(200, json=payload)

    provider = make_provider(Sportmonks, handler)
    items = await provider.live_fixtures()

    assert len(items) == 1
    match = items[0]
    assert match.home == "Liverpool"
    assert match.away == "Manchester City"
    assert match.home_goals == 2
    assert match.away_goals == 1
    assert match.status == "IN_PLAY"
    assert match.source == "Sportmonks"


async def test_live_sync_saves_live_fixtures_and_skips_regular_providers():
    from datetime import datetime, timedelta, timezone

    from football_hunter import service as S
    from football_hunter.data.providers import FixtureData
    from football_hunter.db import models as D
    from football_hunter.db.session import session_scope

    now = datetime.now(timezone.utc)

    class LiveProvider:
        name = "test-live"
        reliability = 0.8

        async def live_fixtures(self):
            return [FixtureData(
                source=self.name,
                external_id="live-123",
                league_code="TL",
                league_name="Test League",
                home="Alpha",
                away="Beta",
                kickoff=now + timedelta(minutes=10),
                status="IN_PLAY",
                home_goals=1,
                away_goals=0,
                fetched_at=now,
            )]

    class RegularProvider:
        name = "test-regular"
        reliability = 0.8

        async def fixtures(self, start, end):
            raise AssertionError("Regular provider must not run during live sync")

    with session_scope() as session:
        errors, retrieved = await S.sync_fixture_window(
            session,
            [LiveProvider(), RegularProvider()],
            now,
            now + timedelta(days=1),
            live=True,
        )

        assert not errors
        assert retrieved == {("test-live", "live-123")}

        match = session.query(D.Fixture).filter_by(
            source="test-live",
            external_id="live-123",
        ).one()

        assert match.status == "IN_PLAY"
        assert match.home_goals == 1
        assert match.away_goals == 0

    print("LIVE DATABASE SYNC: PASSED")

async def test_unexpected_live_provider_error_does_not_block_next_provider():
    from datetime import datetime, timedelta, timezone

    from football_hunter import service as S
    from football_hunter.data.providers import FixtureData
    from football_hunter.db import models as D
    from football_hunter.db.session import session_scope

    now = datetime.now(timezone.utc)

    class BrokenProvider:
        name = "test-broken-live"
        reliability = 0.7

        async def live_fixtures(self):
            raise RuntimeError("simulated provider failure")

    class HealthyProvider:
        name = "test-healthy-live"
        reliability = 0.8

        async def live_fixtures(self):
            return [FixtureData(
                source=self.name,
                external_id="healthy-123",
                league_code="TL",
                league_name="Test League",
                home="Alpha",
                away="Beta",
                kickoff=now + timedelta(minutes=10),
                status="IN_PLAY",
                home_goals=1,
                away_goals=0,
                fetched_at=now,
            )]

    with session_scope() as session:
        errors, retrieved = await S.sync_fixture_window(
            session,
            [BrokenProvider(), HealthyProvider()],
            now,
            now + timedelta(days=1),
            live=True,
        )

        assert any("test-broken-live" in error for error in errors)
        assert ("test-healthy-live", "healthy-123") in retrieved

        saved = session.query(D.Fixture).filter_by(
            source="test-healthy-live",
            external_id="healthy-123",
        ).one()
        assert saved.status == "IN_PLAY"

