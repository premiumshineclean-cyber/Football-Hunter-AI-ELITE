"""R0: the app's backtest walks forward by season, bets only at pre-closing prices and uses closing
prices only for closing-line value (football-quant skill, section 1)."""
import random
from datetime import datetime, timedelta, timezone

import pytest

from football_hunter.analytics.backtest import backtest, season_of
from football_hunter.analytics.opportunity import Result, _team_key
from football_hunter.core.devig import devig

TEAMS = ["Ajax", "Feyenoord", "PSV", "Twente", "Utrecht", "Vitesse"]


def season_rows(start: datetime, n: int, seed: int) -> list[Result]:
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        h, a = rnd.sample(TEAMS, 2)
        out.append(Result(start + timedelta(days=i * 2), "N1", h, a, rnd.randint(0, 3), rnd.randint(0, 3)))
    return out


S1 = season_rows(datetime(2024, 8, 10, 15, tzinfo=timezone.utc), 140, 1)   # season 2425
S2 = season_rows(datetime(2025, 8, 9, 15, tzinfo=timezone.utc), 140, 2)    # season 2526


def key(r):
    return (_team_key(r.home), _team_key(r.away), r.kickoff.date())


def test_season_of_uses_the_loaders_july_boundary():
    assert season_of(datetime(2025, 6, 30, tzinfo=timezone.utc)) == "2425"
    assert season_of(datetime(2025, 7, 1, tzinfo=timezone.utc)) == "2526"


def test_walk_forward_by_season_tests_only_later_seasons():
    rep = backtest(S1 + S2)
    assert rep["split"] == "season"
    assert rep["train_matches"] == len(S1) and rep["test_matches"] == len(S2)
    assert list(rep["by_season"]) == ["2526"]


def test_one_season_falls_back_to_a_labelled_date_split():
    rep = backtest(S2)
    assert rep["split"].startswith("chronological")
    assert 0 < rep["test_matches"] < len(S2)


def test_closing_prices_are_never_a_bet_price():
    closing = {key(r): {("1X2", "home"): 9.0, ("1X2", "draw"): 9.0, ("1X2", "away"): 9.0} for r in S2}
    assert backtest(S1 + S2, closing_odds=closing)["roi"] is None


def test_bets_use_pre_closing_prices_and_closing_prices_give_clv():
    pre = {key(r): {("1X2", "draw"): 20.0} for r in S2}       # absurdly long: every draw is "value"
    close_set = (2.0, 3.4, 4.0)
    closing = {key(r): dict(zip([("1X2", "home"), ("1X2", "draw"), ("1X2", "away")], close_set)) for r in S2}
    rep = backtest(S1 + S2, bet_odds=pre, closing_odds=closing)
    roi = rep["roi"]["overall"]
    assert roi["n"] > 0 and roi["avg_odds"] == pytest.approx(20.0)
    assert rep["roi"]["benchmark"] == "pre-closing"
    lo, hi = roi["roi_ci95"]
    assert lo <= roi["roi"] <= hi
    expected_clv = 20.0 * devig(list(close_set), "shin")[1] - 1
    assert roi["mean_clv"] == pytest.approx(expected_clv) and roi["clv_bets"] == roi["n"]


def test_only_test_season_matches_are_bet():
    pre = {key(r): {("1X2", "draw"): 20.0} for r in S1 + S2}
    rep = backtest(S1 + S2, bet_odds=pre)
    assert rep["roi"]["overall"]["n"] <= len(S2)
