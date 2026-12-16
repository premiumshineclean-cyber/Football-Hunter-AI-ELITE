import numpy as np
import pytest

from football_hunter.analytics.simulation import simulate_scorelines


def test_simulation_reports_exact_probabilities_and_expected_goals():
    matrix = np.array([[0.4, 0.1], [0.2, 0.3]])
    result = simulate_scorelines(matrix, simulations=20000, seed=7)
    assert result["outcomes"]["home"]["exact"] == pytest.approx(0.2)
    assert result["outcomes"]["draw"]["exact"] == pytest.approx(0.7)
    assert result["outcomes"]["away"]["exact"] == pytest.approx(0.1)
    assert result["expected_goals_home"] == pytest.approx(0.5)
    assert result["expected_goals_away"] == pytest.approx(0.4)
    assert sum(item["simulations"] for item in result["top_scores"]) <= 20000


def test_simulation_is_reproducible_and_reports_both_rates():
    matrix = np.array([[0.25, 0.25], [0.25, 0.25]])
    first = simulate_scorelines(matrix, simulations=5000, seed=123)
    second = simulate_scorelines(matrix, simulations=5000, seed=123)
    assert first == second
    assert 0 <= first["btts_yes"]["simulated"] <= 1
    assert 0 <= first["over_2_5"]["exact"] <= 1


@pytest.mark.parametrize("matrix", [
    [],
    [[0.1, 0.2]],
    [[-0.1, 0.2], [0.3, 0.4]],
    [[float("nan"), 0.0], [0.0, 1.0]],
    [[0.0, 0.0], [0.0, 0.0]],
])
def test_simulation_rejects_invalid_matrices(matrix):
    with pytest.raises(ValueError):
        simulate_scorelines(matrix)


def test_simulation_rejects_invalid_sample_count():
    with pytest.raises(ValueError):
        simulate_scorelines([[0.5, 0.5], [0.5, 0.5]], simulations=0)


def test_wilson_interval_is_bounded_and_contains_observed_rate():
    from football_hunter.analytics.simulation import wilson_interval
    lo, hi = wilson_interval(0.25, 10000)
    assert 0 <= lo < 0.25 < hi <= 1


def test_wilson_interval_rejects_zero_simulations():
    from football_hunter.analytics.simulation import wilson_interval
    import pytest
    with pytest.raises(ValueError):
        wilson_interval(0.5, 0)
