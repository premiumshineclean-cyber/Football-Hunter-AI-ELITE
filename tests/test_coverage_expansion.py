"""Wider free coverage: ESPN windows and tiers, statuses and league codes, and an uncut analysis."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from football_hunter import full_analysis as FA
from football_hunter import service as S
from football_hunter.config import Settings
from football_hunter.data.open_sources import ESPNProvider
from football_hunter.data.providers import FixtureData, OpenLigaDB, build_providers
from football_hunter.db.session import session_scope
from tests.conftest import make_future, make_history

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _espn_event(eid, kickoff, name, state, completed, home_score, away_score):
    return {
        "id": eid,
        "date": kickoff.strftime("%Y-%m-%dT%H:%MZ"),
        "status": {"type": {"name": name, "state": state, "completed": completed}},
        "competitions": [
            {
                "competitors": [
                    {
                        "homeAway": "home",
                        "score": home_score,
                        "team": {"displayName": "Sheffield Wednesday"},
                    },
                    {
                        "homeAway": "away",
                        "score": away_score,
                        "team": {"displayName": "Coventry City"},
                    },
                ]
            }
        ],
    }


async def test_espn_reads_the_whole_window_with_app_statuses_and_shared_league_codes():
    start, end = NOW - timedelta(days=1), NOW + timedelta(days=5)
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        league = request.url.path.split("/")[-2]
        seen.append((league, request.url.params.get("dates")))
        if league == "xxx.9":
            return httpx.Response(404, json={"code": 404, "message": "unknown league"})
        if league == "eng.2":
            return httpx.Response(
                200,
                json={
                    "leagues": [{"name": "English League Championship"}],
                    "events": [
                        _espn_event(
                            "1",
                            NOW - timedelta(hours=12),
                            "STATUS_FULL_TIME",
                            "post",
                            True,
                            "2",
                            "1",
                        ),
                        _espn_event(
                            "2",
                            NOW + timedelta(days=2),
                            "STATUS_SCHEDULED",
                            "pre",
                            False,
                            "0",
                            "0",
                        ),
                        _espn_event(
                            "3",
                            NOW + timedelta(days=9),
                            "STATUS_SCHEDULED",
                            "pre",
                            False,
                            "0",
                            "0",
                        ),
                    ],
                },
            )
        return httpx.Response(200, json={"events": []})

    provider = ESPNProvider(
        leagues="eng.2,xxx.9,ger.3",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    rows = await provider.fixtures(start, end)

    window = f"{start - timedelta(days=1):%Y%m%d}-{end + timedelta(days=1):%Y%m%d}"
    assert sorted(seen) == [("eng.2", window), ("ger.3", window), ("xxx.9", window)]
    by_id = {r.external_id: r for r in rows}
    assert sorted(by_id) == ["1", "2"]  # the match nine days out is outside the window
    assert (by_id["1"].status, by_id["1"].home_goals, by_id["1"].away_goals) == (
        "FINISHED",
        2,
        1,
    )
    assert (by_id["2"].status, by_id["2"].home_goals, by_id["2"].away_goals) == (
        "SCHEDULED",
        None,
        None,
    )
    assert {r.league_code for r in rows} == {
        "ELC"
    }  # football-data's Championship, not "eng.2"
    assert provider.last_error is None  # one league unknown to ESPN is not an outage


def test_default_sources_reach_second_and_third_tiers(monkeypatch):
    for name in (
        "ESPN_LEAGUES",
        "ESPN_ENABLED",
        "OPENLIGADB_LEAGUES",
        "OPENLIGADB_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    providers = {p.name: p for p in build_providers(Settings(_env_file=None))}
    espn = set(providers["ESPN"].leagues)
    assert {
        "eng.2",
        "eng.3",
        "eng.4",
        "esp.2",
        "ger.2",
        "ger.3",
        "ita.2",
        "fra.2",
        "ned.2",
        "sco.2",
    } <= espn
    assert {"bl1", "bl2", "bl3"} <= set(providers["OpenLigaDB"].leagues)

    monkeypatch.setenv("ESPN_LEAGUES", "eng.1,ned.2")
    providers = {p.name: p for p in build_providers(Settings(_env_file=None))}
    assert providers["ESPN"].leagues == ["eng.1", "ned.2"]


def test_openligadb_second_bundesliga_shares_football_data_uk_league():
    record = {
        "matchID": 7,
        "matchDateTimeUTC": (NOW + timedelta(days=1))
        .isoformat()
        .replace("+00:00", "Z"),
        "matchIsFinished": False,
        "leagueShortcut": "bl2",
        "leagueName": "2. Fußball-Bundesliga",
        "team1": {"teamName": "Hertha BSC"},
        "team2": {"teamName": "Schalke 04"},
    }
    assert OpenLigaDB._parse_match(record, "bl2", NOW).league_code == "FDUK-D2"


def test_a_league_is_fitted_once_per_session_for_its_upcoming_fixtures():
    with session_scope() as s:
        S.upsert_fixtures(s, make_history(400) + make_future())
        upcoming = S.fixtures_between(
            s,
            datetime.now(timezone.utc),
            datetime.now(timezone.utc) + timedelta(days=1),
        )
        assert len(upcoming) == 3
        assert all(S.predict_fixture(s, fx) is not None for fx in upcoming)
        assert len(s.info["ratings_by_league"]) == 1


def test_full_analysis_is_not_cut_at_forty_fixtures():
    teams = [
        "Ajax",
        "PSV",
        "Feyenoord",
        "Twente",
        "Utrecht",
        "Heerenveen",
        "Groningen",
        "Vitesse",
        "Willem II",
        "Excelsior",
    ]
    pairs = [(h, a) for i, h in enumerate(teams) for a in teams[i + 1 :]]
    rows = [
        FixtureData(
            "test",
            f"u{i}",
            "DED",
            "Eredivisie",
            h,
            a,
            NOW + timedelta(hours=1 + i),
            "SCHEDULED",
            None,
            None,
            NOW,
        )
        for i, (h, a) in enumerate(pairs)
    ]
    assert len(rows) == 45
    with session_scope() as s:
        S.upsert_fixtures(s, rows)
        out = FA.run(s, days=2, record=False)
    assert out["fixtures_analysed"] == 45


@pytest.fixture
def bridge(monkeypatch):
    from football_hunter.bridge import app

    monkeypatch.setenv("BRIDGE_API_TOKEN", "c" * 40)
    return TestClient(app)


def test_fixtures_endpoint_serves_a_busy_day_beyond_two_hundred(bridge):
    start, _ = S.amsterdam_day_bounds(datetime.now(timezone.utc), 0)
    with session_scope() as s:
        S.upsert_fixtures(
            s,
            [
                FixtureData(
                    "test",
                    f"d{i}",
                    "TL",
                    "Test League",
                    f"Home {i}",
                    f"Away {i}",
                    start + timedelta(hours=9, minutes=i),
                    "TIMED",
                    None,
                    None,
                    NOW,
                )
                for i in range(230)
            ],
        )
    r = bridge.get(
        "/bridge/v1/fixtures?day=today&limit=500",
        headers={"Authorization": "Bearer " + "c" * 40},
    )
    assert r.status_code == 200
    assert r.json()["count"] == 230
