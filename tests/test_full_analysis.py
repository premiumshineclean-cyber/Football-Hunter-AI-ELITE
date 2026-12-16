"""One-press full analysis: tendencies, sections, advice ranking, recording and the endpoint."""

import math
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from football_hunter import full_analysis as FA
from football_hunter import service as S
from football_hunter import track_record as TR
from football_hunter.analytics import models as M
from football_hunter.data.providers import FixtureData
from football_hunter.data.statsbomb_import import _upsert_stat, team_player_sot_rates
from football_hunter.db import models as D
from football_hunter.db.session import session_scope
from football_hunter.patterns import TeamMatch

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
TOKEN = "f" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}

# 20 results with 5 draws (25 %) and a single 2-1: an ordinary team.
ORDINARY = [
    (1, 1),
    (0, 0),
    (2, 2),
    (1, 1),
    (0, 0),
    (1, 0),
    (2, 0),
    (3, 1),
    (1, 0),
    (3, 0),
    (4, 1),
    (2, 1),
    (0, 1),
    (0, 2),
    (1, 3),
    (0, 1),
    (0, 3),
    (1, 4),
    (1, 2),
    (2, 3),
]
DRAWERS = (
    [(1, 1)] * 7
    + [(0, 0)] * 5
    + [(1, 0), (0, 1), (2, 0), (0, 2), (3, 1), (1, 3), (2, 1), (1, 2)]
)
STALEMATE = (
    [(1, 1)] * 5
    + [(0, 0)] * 4
    + [
        (1, 0),
        (0, 1),
        (2, 0),
        (0, 2),
        (3, 1),
        (1, 3),
        (2, 1),
        (1, 2),
        (3, 0),
        (0, 3),
        (4, 1),
    ]
)
REPEATERS = [(2, 1)] * 9 + [
    (1, 1),
    (0, 0),
    (0, 1),
    (1, 0),
    (2, 0),
    (0, 2),
    (1, 3),
    (3, 1),
    (2, 2),
    (0, 3),
    (3, 0),
]
LOSERS_12 = [(1, 2)] * 9 + [
    (1, 1),
    (0, 0),
    (0, 1),
    (1, 0),
    (2, 0),
    (0, 2),
    (1, 3),
    (3, 1),
    (2, 2),
    (0, 3),
    (3, 0),
]


def _rows(team, results, league="L"):
    return [
        TeamMatch(
            team=team,
            league=league,
            home=i % 2 == 0,
            goals_for=gf,
            goals_against=ga,
            kickoff=NOW - timedelta(days=7 * (i + 1)),
        )
        for i, (gf, ga) in enumerate(results)
    ]


def league():
    rows = []
    for i in range(10):
        rows += _rows(f"T{i}", ORDINARY)
    for team, results in (
        ("Drawers", DRAWERS),
        ("Stalemate", STALEMATE),
        ("Repeaters", REPEATERS),
        ("Losers", LOSERS_12),
    ):
        rows += _rows(team, results)
    return rows


def ctx(
    home, away, fid=1, matrix=None, markets=None, prices=None, cards=None, shots=None
):
    return FA.FixtureContext(
        fixture_id=fid,
        match=f"{home} - {away}",
        league="L",
        home=home,
        away=away,
        kickoff=NOW + timedelta(days=1),
        matrix=matrix,
        markets=markets,
        prices=prices,
        cards=cards,
        shots=shots,
    )


# --------------------------------------------------------------------------- tendencies
def test_profiles_flag_draw_prone_and_repeating_teams_against_the_league_base():
    profiles = FA.score_profiles(league())
    drawers, ordinary, repeaters = (
        profiles[("L", "Drawers")],
        profiles[("L", "T0")],
        profiles[("L", "Repeaters")],
    )
    assert drawers.draw_prone and drawers.draw_p < 0.01 and drawers.draws == 12
    assert not ordinary.draw_prone and not ordinary.repeats_score
    assert (
        repeaters.repeats_score
        and repeaters.top_score == "2-1"
        and repeaters.top_hits == 9
    )
    assert profiles[("L", "Losers")].top_score == "1-2"


def test_small_samples_are_not_profiled():
    rows = _rows("Tiny", ORDINARY[:5]) + [
        r for i in range(4) for r in _rows(f"T{i}", ORDINARY)
    ]
    assert ("L", "Tiny") not in FA.score_profiles(rows)


# --------------------------------------------------------------------------- matrix helpers
def test_top_and_longshot_scores_come_from_the_matrix():
    matrix = M.score_matrix(1.5, 1.0)
    top = FA.top_scores(matrix, 3)
    assert top[0]["probability"] == pytest.approx(float(matrix.max()), abs=1e-4)
    assert [t["probability"] for t in top] == sorted(
        (t["probability"] for t in top), reverse=True
    )
    longs = FA.longshot_scores(matrix, 20.0, 3)
    assert longs and all(x["fair_odds"] >= 20 for x in longs)
    assert [x["probability"] for x in longs] == sorted(
        (x["probability"] for x in longs), reverse=True
    )
    assert FA.score_probability(matrix, "2-1") == pytest.approx(float(matrix[2, 1]))
    assert FA.score_probability(None, "2-1") is None


def test_poisson_at_least():
    assert FA.poisson_at_least(1.0, 1) == pytest.approx(1 - math.exp(-1))
    assert FA.poisson_at_least(1.0, 2) == pytest.approx(1 - 2 * math.exp(-1))
    assert FA.poisson_at_least(0.0, 1) == 0.0


# --------------------------------------------------------------------------- sections
def test_draw_section_needs_a_prone_side_and_prices_the_draw():
    profiles = FA.score_profiles(league())
    markets = {"1X2": {"home": 0.4, "draw": 0.30, "away": 0.30}}
    items = FA.draw_section(
        [
            ctx(
                "Drawers",
                "Stalemate",
                1,
                markets=markets,
                prices={("1X2", "draw"): (3.8, "Bet365")},
            ),
            ctx(
                "Drawers", "T0", 2, markets=markets
            ),  # T0 draws below its league: excluded
            ctx("T1", "T2", 3, markets=markets),  # nobody draw-prone: excluded
        ],
        profiles,
    )
    assert [i["fixture_id"] for i in items] == [1]
    assert items[0]["ev"] == pytest.approx(0.30 * 3.8 - 1, abs=1e-4)
    assert any("Drawers" in r for r in items[0]["reasons"])


def test_repeat_section_detects_two_teams_pointing_at_the_same_final_score():
    profiles = FA.score_profiles(league())
    matrix = M.score_matrix(1.4, 1.1)
    items = FA.repeat_section([ctx("Repeaters", "Losers", 1, matrix=matrix)], profiles)
    assert len(items) == 1
    item = items[0]
    assert (
        item["selection"] == "2-1"
        and item["agreement"] is True
        and item["market"] == "CS"
    )
    assert item["probability"] == pytest.approx(float(matrix[2, 1]), abs=1e-4)
    alone = FA.repeat_section([ctx("Repeaters", "T0", 2, matrix=matrix)], profiles)
    assert alone[0]["agreement"] is False


def test_cards_shots_correct_score_and_longshot_sections():
    matrix = M.score_matrix(1.3, 1.0)
    cards = {
        "expected_total": 5.2,
        "expected_home": 2.4,
        "expected_away": 2.8,
        "league_average": 4.1,
        "over_under": {3.5: 0.78, 4.5: 0.58, 5.5: 0.40},
    }
    shots = {
        "home": [{"player": "Striker", "per_match": 1.4, "matches": 10}],
        "away": [],
    }
    c = ctx(
        "A",
        "B",
        1,
        matrix=matrix,
        markets=M.market_probabilities(matrix),
        cards=cards,
        shots=shots,
        prices={("1X2", "away"): (25.0, "BookX")},
    )
    assert "أكثر من 3.5" in FA.cards_section([c])[0]["reasons"][0]
    shot = FA.shots_section([c])[0]
    assert shot["player"] == "Striker" and shot["p_1plus"] == pytest.approx(
        1 - math.exp(-1.4), abs=1e-4
    )
    assert FA.correct_score_section([c])[0]["scores"][0][
        "probability"
    ] == pytest.approx(float(matrix.max()), abs=1e-4)
    longs = FA.longshot_section([c])
    priced = [x for x in longs if x["priced"]]
    assert (
        priced and priced[0]["price"] == 25.0 and priced[0]["ev"] > 0
    )  # model away ~ 0.3 at 25.0
    assert any(not x["priced"] and x["fair_odds"] >= 20 for x in longs)


# --------------------------------------------------------------------------- advice
def _item(category, **kw):
    base = {
        "fixture_id": kw.pop("fid", 1),
        "match": "A - B",
        "league": "L",
        "kickoff_utc": NOW.isoformat(),
        "category": category,
        "market": "1X2",
        "selection": "draw",
        "label": "x",
        "probability": 0.3,
        "fair_odds": 3.33,
        "price": None,
        "bookmaker": None,
        "ev": None,
        "reasons": ["r"],
    }
    return {**base, **kw}


def test_advice_ranks_strict_engine_then_priced_value_then_unpriced():
    sections = {
        "strongest": [
            _item(
                "strongest",
                fid=1,
                market="1X2",
                selection="home",
                strength_score=80,
                ev=0.03,
                price=2.0,
            )
        ],
        "draws": [_item("draws", fid=2, price=3.8, ev=0.14, both_prone=True)],
        "repeat_scores": [
            _item(
                "repeat_scores",
                fid=3,
                market="CS",
                selection="2-1",
                probability=0.11,
                agreement=True,
            ),
            _item(
                "repeat_scores", fid=4, market="CS", selection="1-0", agreement=False
            ),
        ],
    }
    advice = FA.advise(sections)
    assert [a["category"] for a in advice] == ["strongest", "draws", "repeat_scores"]
    assert all(a["why"] and a["category_label"] for a in advice)
    assert "السعر العادل" in advice[2]["why"][0]
    assert FA.advise({}) == []


# --------------------------------------------------------------------------- settlement and recording
def test_exact_score_test():
    test = TR.exact_score_test("CS", "2-1")
    assert test(2, 1) and not test(1, 2)
    assert (
        TR.exact_score_test("1X2", "draw") is None
        and TR.exact_score_test("CS", "x") is None
    )


def test_recorded_advice_settles_as_won_or_lost():
    kickoff = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=1)
    with session_scope() as s:
        S.upsert_fixtures(
            s,
            [
                FixtureData(
                    "t",
                    "1",
                    "PL",
                    "Premier League",
                    "Alpha",
                    "Beta",
                    kickoff,
                    "TIMED",
                    None,
                    None,
                    kickoff - timedelta(days=2),
                ),
                FixtureData(
                    "t",
                    "2",
                    "PL",
                    "Premier League",
                    "Gamma",
                    "Delta",
                    kickoff,
                    "TIMED",
                    None,
                    None,
                    kickoff - timedelta(days=2),
                ),
            ],
        )
        fx = {f.home_team.name: f for f in s.query(D.Fixture)}
        advice = FA.advise(
            {
                "repeat_scores": [
                    _item(
                        "repeat_scores",
                        fid=fx["Alpha"].id,
                        market="CS",
                        selection="2-1",
                        probability=0.12,
                        agreement=True,
                    ),
                    _item(
                        "repeat_scores",
                        fid=fx["Gamma"].id,
                        market="CS",
                        selection="0-0",
                        probability=0.10,
                        agreement=True,
                    ),
                ]
            }
        )
        before = kickoff - timedelta(hours=5)
        assert (
            FA.record_advice(s, advice, [], {f.id: f for f in fx.values()}, now=before)
            == 2
        )
        assert (
            FA.record_advice(s, advice, [], {f.id: f for f in fx.values()}, now=before)
            == 0
        )  # no duplicates
        for name, (hg, ag) in (("Alpha", (2, 1)), ("Gamma", (1, 1))):
            fx[name].status, fx[name].home_goals, fx[name].away_goals = (
                "FINISHED",
                hg,
                ag,
            )
        assert TR.settle_picks(s, now=kickoff + timedelta(hours=3)) == 2
        picks = {p.selection: p for p in s.query(D.TrackedPick)}
        assert picks["2-1"].status == "won" and picks["0-0"].status == "lost"
        assert {p.origin for p in picks.values()} == {"app"} and picks[
            "2-1"
        ].mode == "app-repeat"
        stats = TR.summary(s, None, now=kickoff + timedelta(hours=3), origin="app")
        assert (
            stats["by_mode"]["app-repeat"]["wins"] == 1
            and stats["by_mode"]["app-repeat"]["settled"] == 2
        )


def test_team_player_sot_rates_use_every_team_match_as_denominator():
    kickoff = datetime.now(timezone.utc) - timedelta(days=30)
    with session_scope() as s:
        S.upsert_fixtures(
            s,
            [
                FixtureData(
                    "t",
                    str(i),
                    "PL",
                    "Premier League",
                    "Alpha",
                    "Beta",
                    kickoff + timedelta(days=7 * i),
                    "FINISHED",
                    1,
                    0,
                    kickoff,
                )
                for i in range(4)
            ],
        )
        fixtures = list(s.query(D.Fixture).order_by(D.Fixture.kickoff))
        team_id = fixtures[0].home_team_id
        shots = [
            [("Nine", "Saved"), ("Nine", "Goal")],
            [("Nine", "Off T")],
            [("Nine", "Saved"), ("Wing", "Goal")],
            [],
        ]
        for fxr, events in zip(fixtures, shots):
            _upsert_stat(
                s,
                fxr.id,
                team_id,
                {
                    "key_events": [
                        {"type": "Shot", "player": p, "outcome": o} for p, o in events
                    ]
                },
                kickoff,
            )
        s.flush()
        rates = team_player_sot_rates(s, team_id)
        assert [r["player"] for r in rates] == ["Nine"]  # Wing shot in one match only
        assert rates[0]["shots_on_target"] == 3 and rates[0]["matches"] == 4
        assert rates[0]["per_match"] == pytest.approx(0.75)
        assert team_player_sot_rates(s, team_id + 999) == []


# --------------------------------------------------------------------------- endpoint and app
@pytest.fixture
def client(monkeypatch):
    from football_hunter.bridge import app

    monkeypatch.setenv("BRIDGE_API_TOKEN", TOKEN)
    return TestClient(app)


def test_full_analysis_endpoint_on_an_empty_database(client):
    r = client.get("/bridge/v1/full-analysis", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["best"] is None and body["advice"] == [] and body["recorded"] == 0
    assert (
        set(body["sections"]) == set(FA.CATEGORIES)
        and "لا يوجد رهان" in body["summary"]
    )
    assert (
        client.get("/bridge/v1/full-analysis?mode=bogus", headers=AUTH).status_code
        == 400
    )
    assert client.get("/bridge/v1/full-analysis").status_code in (401, 403)
    assert client.get("/bridge/v1/record?origin=app", headers=AUTH).status_code == 200


def test_app_has_the_one_press_button_wired_to_the_endpoint():
    from pathlib import Path

    import football_hunter

    html = (
        Path(football_hunter.__file__).parent / "static" / "mobile_app.html"
    ).read_text()
    assert (
        'id="fullHero"' in html
        and "/bridge/v1/full-analysis" in html
        and "function renderFull" in html
    )
    assert "r.by_mode" in html


def test_three_seasons_of_history_by_default():
    from football_hunter.config import get_settings

    assert get_settings().football_data_uk_history_seasons == 3


def test_run_on_a_populated_database_fills_the_model_sections():
    from tests.conftest import make_future, make_history
    with session_scope() as s:
        S.upsert_fixtures(s, make_history(120) + make_future())
        out = FA.run(s, days=2, record=False)
    assert out["fixtures_analysed"] == 3 and out["teams_profiled"] == 6
    assert len(out["sections"]["correct_score"]) == 3
    assert all(len(x["scores"]) == 3 for x in out["sections"]["correct_score"])
    assert out["recorded"] == 0 and isinstance(out["advice"], list)
