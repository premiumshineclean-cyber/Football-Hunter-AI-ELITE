"""MO_MASTER_PLAN.md 6.2: EV / Kelly on hand-computed cases, negative Kelly -> no bet, 2 % cap respected."""
import pytest

from football_hunter.core.value import edge, expected_value, kelly_fraction, suggested_stake


def test_expected_value_known_cases():
    assert expected_value(0.50, 2.10) == pytest.approx(0.05)     # 0.5 * 2.1 - 1
    assert expected_value(0.50, 2.00) == pytest.approx(0.0)
    assert expected_value(0.40, 2.00) == pytest.approx(-0.20)
    assert expected_value(0.25, 4.40) == pytest.approx(0.10)


def test_edge_known_cases():
    assert edge(0.55, 2.0) == pytest.approx(0.05)                # 0.55 - 0.5
    assert edge(0.30, 4.0) == pytest.approx(0.05)
    assert edge(0.20, 4.0) == pytest.approx(-0.05)


def test_kelly_known_cases():
    # (0.5 * 2.1 - 1) / 1.1 = 0.04545...
    assert kelly_fraction(0.50, 2.10) == pytest.approx(0.05 / 1.1)
    # (0.6 * 2 - 1) / 1 = 0.2
    assert kelly_fraction(0.60, 2.00) == pytest.approx(0.20)
    assert kelly_fraction(0.40, 2.00) == pytest.approx(-0.20)


def test_quarter_kelly_stake_below_the_cap():
    # full Kelly 0.04545 -> quarter 0.011364 -> 1000 * 0.011364 = 11.36
    s = suggested_stake(0.50, 2.10, bankroll=1000)
    assert s.amount == pytest.approx(11.36)
    assert s.capped_by is None
    assert s.full_kelly == pytest.approx(0.05 / 1.1)


def test_negative_or_zero_kelly_means_no_bet():
    for p, odds in [(0.40, 2.00), (0.50, 2.00), (0.10, 3.00)]:
        s = suggested_stake(p, odds, bankroll=1000)
        assert s.amount == 0.0
        assert s.fraction == 0.0
        assert s.capped_by == "no_edge"


def test_two_percent_per_pick_cap_is_respected():
    # full Kelly 0.2 -> quarter 0.05 > 0.02 cap -> 1000 * 0.02 = 20
    s = suggested_stake(0.60, 2.00, bankroll=1000)
    assert s.amount == pytest.approx(20.0)
    assert s.fraction <= 0.02 + 1e-12
    assert s.capped_by == "pick_cap"


def test_cap_holds_for_many_large_edges():
    for p in (0.55, 0.7, 0.9, 0.99):
        for odds in (1.5, 2.0, 3.0, 5.0):
            s = suggested_stake(p, odds, bankroll=2500)
            assert s.amount <= 2500 * 0.02 + 1e-9


def test_daily_cap_limits_the_stake_to_what_is_left_today():
    # 10 % of 1000 = 100 daily; 95 already staked -> only 5 left
    s = suggested_stake(0.60, 2.00, bankroll=1000, staked_today=95)
    assert s.amount == pytest.approx(5.0)
    assert s.capped_by == "daily_cap"


def test_daily_budget_exhausted_means_zero():
    s = suggested_stake(0.60, 2.00, bankroll=1000, staked_today=100)
    assert s.amount == 0.0
    assert s.capped_by == "daily_exhausted"
    s = suggested_stake(0.60, 2.00, bankroll=1000, staked_today=250)
    assert s.amount == 0.0


def test_stake_is_rounded_down_never_up():
    s = suggested_stake(0.50, 2.10, bankroll=333)
    assert s.amount <= 333 * (0.05 / 1.1) * 0.25


@pytest.mark.parametrize("p,odds", [(0.0, 2.0), (1.0, 2.0), (-0.1, 2.0), (0.5, 1.0), (0.5, 0.9),
                                    (float("nan"), 2.0), (0.5, float("inf"))])
def test_invalid_inputs_are_rejected(p, odds):
    with pytest.raises(ValueError):
        expected_value(p, odds)
    with pytest.raises(ValueError):
        kelly_fraction(p, odds)


@pytest.mark.parametrize("kwargs", [{"bankroll": 0}, {"bankroll": -5}, {"bankroll": 100, "staked_today": -1},
                                    {"bankroll": 100, "kelly_multiplier": 0}, {"bankroll": 100, "kelly_multiplier": 2}])
def test_invalid_stake_arguments_are_rejected(kwargs):
    with pytest.raises(ValueError):
        suggested_stake(0.6, 2.0, **kwargs)
