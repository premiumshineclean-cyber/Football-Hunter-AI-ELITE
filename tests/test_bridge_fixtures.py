"""The /bridge/v1/fixtures endpoint: day windows (incl. yesterday) and the page cap."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from football_hunter import service as S
from football_hunter.bridge import app
from football_hunter.data.providers import FixtureData
from football_hunter.db.session import session_scope

TOKEN = "b" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("BRIDGE_API_TOKEN", TOKEN)
    return TestClient(app)


def _midday(offset: int) -> datetime:
    """Noon (Amsterdam) of the day `offset` days from today, so the row sits well inside that day."""
    start, _ = S.amsterdam_day_bounds(datetime.now(timezone.utc), offset)
    return start + timedelta(hours=12)


def _row(
    ext: str, home: str, away: str, kickoff: datetime, status: str = "TIMED"
) -> FixtureData:
    return FixtureData(
        "test",
        ext,
        "TL",
        "Test League",
        home,
        away,
        kickoff,
        status,
        None,
        None,
        datetime.now(timezone.utc),
    )


def test_yesterday_returns_only_yesterdays_fixtures(client):
    with session_scope() as s:
        S.upsert_fixtures(
            s,
            [
                _row("y1", "Alpha", "Beta", _midday(-1), "FINISHED"),
                _row("t1", "Gamma", "Delta", _midday(0)),
                _row("m1", "Epsilon", "Zeta", _midday(1)),
            ],
        )

    r = client.get("/bridge/v1/fixtures?day=yesterday", headers=AUTH)

    assert r.status_code == 200
    body = r.json()
    assert body["day"] == "yesterday"
    assert [(f["home"], f["away"]) for f in body["fixtures"]] == [("Alpha", "Beta")]


def test_limit_can_return_a_full_day_beyond_fifty(client):
    with session_scope() as s:
        S.upsert_fixtures(
            s,
            [
                _row(
                    f"d{i}", f"Home {i}", f"Away {i}", _midday(0) + timedelta(minutes=i)
                )
                for i in range(60)
            ],
        )

    r = client.get("/bridge/v1/fixtures?day=today&limit=200", headers=AUTH)

    assert r.status_code == 200
    assert r.json()["count"] == 60


def test_unknown_day_is_rejected_and_names_every_valid_value(client):
    r = client.get("/bridge/v1/fixtures?day=next-week", headers=AUTH)

    assert r.status_code == 400
    assert "yesterday" in r.json()["detail"]
