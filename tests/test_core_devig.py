"""MO_MASTER_PLAN.md 6.1: devig sums to 1 for every method and every result is in (0, 1)."""
import math

import pytest

from football_hunter.analytics.market import shin_probabilities as legacy_shin
from football_hunter.analytics.odds import remove_margin as legacy_remove_margin
from football_hunter.core.devig import DevigMethod, additive, devig, multiplicative, overround, power, shin, shin_with_z

MARKETS = [
    [2.10, 3.40, 3.60],          # typical 1X2, ~5 % margin
    [1.25, 6.50, 12.0],          # heavy favourite
    [1.91, 1.91],                # balanced two-way
    [1.50, 2.70],                # unbalanced two-way
    [3.00, 3.00, 3.00],          # no margin
    [1.05, 15.0, 41.0],          # extreme favourite / long shot
    [2.05, 3.60, 3.90],          # Pinnacle-like low margin
]
METHODS = list(DevigMethod)


@pytest.mark.parametrize("odds", MARKETS)
@pytest.mark.parametrize("method", METHODS)
def test_probabilities_sum_to_one_and_stay_inside_unit_interval(odds, method):
    probs = devig(odds, method)
    assert len(probs) == len(odds)
    assert math.isclose(sum(probs), 1.0, abs_tol=1e-9)
    assert all(0.0 < p < 1.0 for p in probs)


@pytest.mark.parametrize("odds", MARKETS)
@pytest.mark.parametrize("method", METHODS)
def test_order_is_preserved_shorter_price_means_higher_probability(odds, method):
    probs = devig(odds, method)
    for (o1, p1), (o2, p2) in zip(zip(odds, probs), list(zip(odds, probs))[1:]):
        if o1 < o2:
            assert p1 > p2
        elif o1 == o2:
            assert math.isclose(p1, p2, abs_tol=1e-12)


def test_multiplicative_known_values():
    # implied 0.5 + 0.5 + 0.1 = 1.1 -> 0.4545..., 0.4545..., 0.0909...
    assert multiplicative([2.0, 2.0, 10.0]) == pytest.approx([0.5 / 1.1, 0.5 / 1.1, 0.1 / 1.1])


def test_additive_known_values():
    # implied 0.55 + 0.55 = 1.1 -> subtract 0.05 each -> 0.5 / 0.5
    assert additive([1 / 0.55, 1 / 0.55]) == pytest.approx([0.5, 0.5])
    # 0.6 + 0.5 = 1.1 -> 0.55 / 0.45
    assert additive([1 / 0.6, 2.0]) == pytest.approx([0.55, 0.45])


def test_additive_falls_back_when_a_long_shot_would_go_negative():
    odds = [1.05, 15.0, 41.0, 60.0, 80.0, 120.0]
    assert additive(odds) == pytest.approx(multiplicative(odds))


def test_power_known_value_two_way():
    # Symmetric market: power devig must give exactly 0.5 / 0.5.
    assert power([1.90, 1.90]) == pytest.approx([0.5, 0.5])


def test_power_corrects_longshot_bias_relative_to_multiplicative():
    odds = [1.25, 6.50, 12.0]
    pw, mult = power(odds), multiplicative(odds)
    assert pw[0] > mult[0]       # favourite gets more
    assert pw[2] < mult[2]       # long shot gets less


def test_shin_insider_share_is_zero_without_margin_and_positive_with_margin():
    _, z0 = shin_with_z([3.0, 3.0, 3.0])
    _, z1 = shin_with_z([2.10, 3.40, 3.60])
    assert z0 == 0.0
    assert 0.0 < z1 < 0.1


def test_shin_matches_the_existing_project_implementation():
    for odds in MARKETS:
        assert shin(odds) == pytest.approx(legacy_shin(odds)[0], abs=1e-7)


def test_power_and_multiplicative_match_the_existing_project_implementation():
    for odds in MARKETS:
        assert power(odds) == pytest.approx(legacy_remove_margin(odds, "power"), abs=1e-6)
        assert multiplicative(odds) == pytest.approx(legacy_remove_margin(odds, "proportional"), abs=1e-12)


def test_negative_margin_is_handled():
    odds = [2.2, 2.2]  # sum of implied 0.909 < 1 (arbitrage-like)
    for method in METHODS:
        assert devig(odds, method) == pytest.approx([0.5, 0.5])


def test_overround():
    assert overround([2.0, 2.0]) == pytest.approx(0.0)
    assert overround([1.90, 1.90]) == pytest.approx(2 / 1.9 - 1)


def test_default_method_is_power():
    odds = [2.10, 3.40, 3.60]
    assert devig(odds) == power(odds)


@pytest.mark.parametrize("bad", [[2.0], [], [1.0, 2.0], [0.5, 3.0], [2.0, float("nan")], [2.0, float("inf")],
                                 [2.0, -3.0]])
def test_invalid_odds_are_rejected(bad):
    with pytest.raises(ValueError):
        devig(bad)


def test_unknown_method_is_rejected():
    with pytest.raises(ValueError):
        devig([2.0, 2.0], "magic")
