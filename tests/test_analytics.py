import math

import pytest

from football_hunter.analytics import metrics as X
from football_hunter.analytics import models as M
from football_hunter.analytics import odds as O
from football_hunter.analytics import risk as R
from football_hunter.analytics import tickets as T
from tests.conftest import make_history


def results():
    return [(f.home, f.away, f.home_goals, f.away_goals) for f in make_history(120)]


def test_probabilities_are_coherent():
    r = M.fit_ratings(results())
    p = M.predict_match(r, "Alpha", "Beta")["markets"]
    assert math.isclose(sum(p["1X2"].values()), 1, abs_tol=1e-9)
    assert math.isclose(p["OU2.5"]["over"] + p["OU2.5"]["under"], 1)
    assert p["OU0.5"]["over"] > p["OU1.5"]["over"] > p["OU2.5"]["over"] > p["OU3.5"]["over"]
    assert math.isclose(p["DC"]["1X"], p["1X2"]["home"] + p["1X2"]["draw"])


def test_insufficient_data_refuses_prediction():
    r = M.fit_ratings(results())
    with pytest.raises(M.InsufficientData):
        M.predict_match(r, "Alpha", "Unknown FC")


def test_zero_goal_history_is_insufficient():
    with pytest.raises(M.InsufficientData):
        M.fit_ratings([("Alpha", "Beta", 0, 0)] * 30)


def test_dixon_coles_matrix_normalised_and_stronger_home_wins_more():
    m = M.score_matrix(2.2, 0.8)
    assert math.isclose(m.sum(), 1)
    p = M.market_probabilities(m)["1X2"]
    assert p["home"] > p["draw"] > p["away"]


def test_elo_zero_sum_and_direction():
    a, b = M.elo_update(1500, 1500, 3, 0)
    assert a > 1500 > b and math.isclose(a + b, 3000)


def test_margin_removal_and_ev():
    fair = O.remove_margin([2.0, 3.4, 3.8])
    assert math.isclose(sum(fair), 1)
    assert math.isclose(sum(O.remove_margin([2.0, 3.4, 3.8], "power")), 1, abs_tol=1e-6)
    assert O.margin([2.0, 3.4, 3.8]) > 0
    assert math.isclose(O.expected_value(0.5, 2.2), 0.1)
    assert not O.is_value(0.5, 2.05, uncertainty=0.05)  # high odds alone are not value
    assert O.unusual_movement(2.0, 1.7)


def test_fair_market_probabilities_ignore_incomplete_markets():
    from football_hunter.analytics.odds import fair_probabilities_by_bookmaker

    fair = fair_probabilities_by_bookmaker({
        "book-a": {
            "1X2": {"home": 2.0, "draw": 3.5, "away": 4.0},
            "OU2.5": {"over": 1.9},
        },
        "book-b": {"OU2.5": {"over": 2.0, "under": 2.0}},
    })
    assert set(fair) == {("1X2", "home"), ("1X2", "draw"), ("1X2", "away"),
                         ("OU2.5", "over"), ("OU2.5", "under")}
    assert sum(fair[("OU2.5", x)] for x in ("over", "under")) == pytest.approx(1.0)


def test_extended_historical_market_coverage():
    from football_hunter.analytics.opportunity import MARKETS

    assert {("1X2", "home"), ("1X2", "draw"), ("1X2", "away"),
            ("BTTS", "yes"), ("BTTS", "no"),
            ("OU0.5", "over"), ("OU3.5", "under")} <= {
                (market.market, market.selection) for market in MARKETS.values()
            }


def test_home_away_win_rates_follow_target_team_not_historical_venue():
    from datetime import datetime, timezone
    from football_hunter.analytics.opportunity import Result, _count

    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = [
        Result(now, "League", "Alpha", "Beta", 2, 0),  # Alpha win; Beta loss
        Result(now, "League", "Gamma", "Alpha", 1, 0),  # Alpha loss away
    ]
    assert _count(rows, "home_win", "Alpha", "home") == 1
    assert _count(rows, "home_win", "Beta", "away") == 1
    assert _count(rows, "away_win", "Beta", "away") == 0


def test_metrics():
    assert X.brier([1.0, 0.0], [True, False]) == 0
    assert X.log_loss([0.5, 0.5], [True, False]) == pytest.approx(math.log(2))
    assert X.closing_line_value(2.1, 2.0) == pytest.approx(0.05)


def test_walk_forward_uses_only_past():
    from datetime import datetime, timedelta
    base = datetime(2024, 1, 1)
    res = [(base + timedelta(days=i), f.home, f.away, f.home_goals, f.away_goals) for i, f in enumerate(make_history(100))]
    seen = []

    def fit(train):
        seen.append(len(train))
        return M.fit_ratings(train)

    out = X.walk_forward(res, fit, lambda r, h, a: M.predict_match(r, h, a)["markets"]["1X2"], min_train=60)
    assert out and seen == sorted(seen) and seen[0] == 60


def cand(fid, odds, prob, age=1.0, market="1X2"):
    return T.Candidate(fid, f"M{fid}", "L", market, "home", odds, prob, age)


def test_ticket_generation_filters_and_combines():
    cands = [cand(1, 1.5, 0.75), cand(2, 1.45, 0.78), cand(3, 1.5, 0.74), cand(4, 3.0, 0.4),
             cand(5, 1.5, 0.80, age=100), cand(6, 1.0, 0.9)]
    out = T.generate(cands, "low", 2, max_age_hours=24)
    assert out
    for tk in out:
        ids = [c.fixture_id for c in tk["legs"]]
        assert len(set(ids)) == 2 and not {4, 5, 6} & set(ids)
        assert tk["odds"] == pytest.approx(tk["legs"][0].odds * tk["legs"][1].odds)
        assert tk["prob"] < min(c.prob for c in tk["legs"])  # uncertainty haircut applied


def test_ticket_one_selection_per_match_and_no_invention():
    assert T.generate([cand(1, 1.5, 0.75)], "low", 3) == []
    same = [cand(1, 1.5, 0.75), cand(1, 1.55, 0.76), cand(2, 1.5, 0.75)]
    for tk in T.generate(same, "low", 2):
        assert len({c.fixture_id for c in tk["legs"]}) == 2


def test_risk_controls():
    ok = R.check_stake(10, 1000, 0.02)
    assert ok.allowed
    assert R.check_stake(50, 1000, 0.02).reason == "exceeds_max_stake"
    assert R.check_stake(10, 1000, 0.02, today_loss=95, daily_limit=100).reason == "daily_limit"
    assert R.check_stake(15, 1000, 0.02, last_bet_lost=True, previous_stake=10).reason == "chasing_losses"
