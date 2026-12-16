"""MO_MASTER_PLAN.md 6.3 (strength in 0-100, tiers right at the boundaries) and 6.4 (CLV above/below/equal)."""
import itertools

import pytest

from football_hunter.core.clv import clv_from_fair_probability, clv_from_odds
from football_hunter.core.strength import (
    NEUTRAL, Tier, agreement, eligibility, norm_ev, strength_score, tier_for)

# ---------------------------------------------------------------- strength


def test_strength_is_always_between_0_and_100():
    evs = [-0.5, -0.02, 0.0, 0.01, 0.05, 0.10, 0.5, 3.0]
    probs = [None, 0.0, 0.2, 0.5, 0.9, 1.0]
    units = [0.0, 0.3, 1.0]
    for ev, pm, pk, dq, lr, clv in itertools.product(evs, probs, probs, units, units, units):
        s = strength_score(ev, p_model=pm, p_market=pk, data_quality=dq, league_reliability=lr,
                           market_clv_history=clv)
        assert 0.0 <= s <= 100.0


def test_strength_known_value():
    # EV 5 % -> norm 0.5 -> 0.225 ; agreement 1 - 0.02*4 = 0.92 -> 0.184 ; dq 0.8 -> 0.12 ;
    # league 0.5 -> 0.05 ; clv 0.5 -> 0.05  => 0.629 -> 62.9
    s = strength_score(0.05, p_model=0.52, p_market=0.50, data_quality=0.8)
    assert s == pytest.approx(62.9)


def test_strength_is_maximal_when_everything_is_perfect():
    assert strength_score(0.10, p_model=0.5, p_market=0.5, data_quality=1, league_reliability=1,
                          market_clv_history=1) == pytest.approx(100.0)
    assert strength_score(0.0, p_model=0.0, p_market=1.0, data_quality=0, league_reliability=0,
                          market_clv_history=0) == pytest.approx(0.0)


def test_norm_ev_and_agreement():
    assert norm_ev(-0.1) == 0.0
    assert norm_ev(0.05) == pytest.approx(0.5)
    assert norm_ev(0.25) == 1.0
    assert agreement(0.5, 0.5) == 1.0
    assert agreement(0.6, 0.5) == pytest.approx(0.6)
    assert agreement(0.9, 0.5) == 0.0          # clamped, never negative
    assert agreement(None, 0.5) == NEUTRAL


@pytest.mark.parametrize("value,expected", [
    (100.0, Tier.GOLD), (75.0, Tier.GOLD), (74.999, Tier.SILVER),
    (60.0, Tier.SILVER), (59.999, Tier.BRONZE), (45.0, Tier.BRONZE),
    (44.999, None), (0.0, None),
])
def test_tier_boundaries(value, expected):
    assert tier_for(value) == expected


@pytest.mark.parametrize("bad", [-0.1, 100.1, float("nan")])
def test_tier_rejects_out_of_range(bad):
    with pytest.raises(ValueError):
        tier_for(bad)


@pytest.mark.parametrize("kwargs", [{"data_quality": 1.5}, {"data_quality": -0.1},
                                    {"data_quality": 0.5, "league_reliability": 2.0}])
def test_strength_rejects_components_outside_unit_interval(kwargs):
    with pytest.raises(ValueError):
        strength_score(0.05, p_model=0.5, p_market=0.5, **kwargs)


# ---------------------------------------------------------------- display gates

GOOD = dict(ev=0.05, odds=2.10, data_age_hours=2, max_data_age_hours=24, has_pinnacle=True, price_age_minutes=3)


def test_eligible_pick_passes_every_gate():
    e = eligibility(**GOOD)
    assert e.ok and not e.low_confidence and e.reasons == ()


@pytest.mark.parametrize("change,reason", [
    ({"ev": 0.02}, "ev_below_min"),             # must be strictly greater than 2 %
    ({"ev": 0.0199}, "ev_below_min"),
    ({"odds": 1.39}, "odds_out_of_range"),
    ({"odds": 6.01}, "odds_out_of_range"),
    ({"data_age_hours": 25}, "data_too_old"),
    ({"price_age_minutes": 10.5}, "price_too_old"),
])
def test_each_gate_blocks(change, reason):
    e = eligibility(**{**GOOD, **change})
    assert not e.ok and reason in e.reasons


@pytest.mark.parametrize("odds", [1.40, 6.00])
def test_odds_range_is_inclusive(odds):
    assert eligibility(**{**GOOD, "odds": odds}).ok


def test_missing_pinnacle_is_shown_as_low_confidence_not_hidden():
    e = eligibility(**{**GOOD, "has_pinnacle": False})
    assert e.ok and e.low_confidence


# ---------------------------------------------------------------- CLV


def test_clv_from_fair_probability_above_equal_below():
    assert clv_from_fair_probability(2.20, 0.50) == pytest.approx(0.10)    # beat the close
    assert clv_from_fair_probability(2.00, 0.50) == pytest.approx(0.0)     # matched it
    assert clv_from_fair_probability(1.80, 0.50) == pytest.approx(-0.10)   # line moved against us


def test_clv_from_odds_above_equal_below():
    assert clv_from_odds(2.20, 2.00) == pytest.approx(0.10)
    assert clv_from_odds(2.00, 2.00) == pytest.approx(0.0)
    assert clv_from_odds(1.80, 2.00) == pytest.approx(-0.10)


def test_clv_matches_existing_track_record_definition():
    # track_record._apply_clv: pick.price * probability - 1
    price, closing_prob = 2.35, 0.46
    assert clv_from_fair_probability(price, closing_prob) == pytest.approx(price * closing_prob - 1)


@pytest.mark.parametrize("args", [(1.0, 0.5), (2.0, 0.0), (2.0, 1.0), (float("nan"), 0.5)])
def test_clv_from_fair_probability_rejects_bad_inputs(args):
    with pytest.raises(ValueError):
        clv_from_fair_probability(*args)


@pytest.mark.parametrize("args", [(1.0, 2.0), (2.0, 1.0), (float("nan"), 2.0), (2.0, float("inf"))])
def test_clv_from_odds_rejects_bad_inputs(args):
    with pytest.raises(ValueError):
        clv_from_odds(*args)
