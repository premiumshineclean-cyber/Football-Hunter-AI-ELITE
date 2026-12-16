"""Monte Carlo scoreline simulation based on a validated model score matrix."""
from __future__ import annotations

from collections import Counter

import numpy as np


def wilson_interval(probability: float, simulations: int, z: float = 1.96):
    """95% Wilson interval for Monte Carlo sampling error only."""
    n = int(simulations)
    if n <= 0:
        raise ValueError("simulations must be positive")
    p = min(1.0, max(0.0, float(probability)))
    k = min(n, max(0, round(p * n)))
    phat = k / n
    z2 = z * z
    den = 1.0 + z2 / n
    center = (phat + z2 / (2 * n)) / den
    margin = z * ((phat * (1 - phat) / n + z2 / (4 * n * n)) ** 0.5) / den
    return max(0.0, center - margin), min(1.0, center + margin)


def simulate_scorelines(matrix, simulations: int = 20_000, seed: int = 42, top_n: int = 5) -> dict:
    """Sample scorelines from a normalized joint score matrix and report exact + sampled rates."""
    values = np.asarray(matrix, dtype=float)
    if values.ndim != 2 or values.shape[0] != values.shape[1] or values.size == 0:
        raise ValueError("score matrix must be a non-empty square matrix")
    if not np.all(np.isfinite(values)) or np.any(values < 0):
        raise ValueError("score matrix must contain finite non-negative probabilities")
    total = float(values.sum())
    if total <= 0:
        raise ValueError("score matrix must have positive total probability")
    if not isinstance(simulations, int) or simulations < 1 or simulations > 1_000_000:
        raise ValueError("simulations must be an integer between 1 and 1,000,000")
    if not isinstance(top_n, int) or top_n < 1 or top_n > 20:
        raise ValueError("top_n must be an integer between 1 and 20")

    probabilities = (values / total).ravel()
    size = values.shape[0]
    rng = np.random.default_rng(seed)
    draws = rng.choice(probabilities.size, size=simulations, p=probabilities)
    home_goals = draws // size
    away_goals = draws % size
    sampled = Counter(zip(home_goals.tolist(), away_goals.tolist()))

    rows, cols = np.indices(values.shape)
    exact_home = float(values[rows > cols].sum() / total)
    exact_draw = float(values[rows == cols].sum() / total)
    exact_away = float(values[rows < cols].sum() / total)
    exact_btts = float(values[(rows > 0) & (cols > 0)].sum() / total)
    exact_over25 = float(values[(rows + cols) > 2.5].sum() / total)
    exact_xg_home = float((values * rows).sum() / total)
    exact_xg_away = float((values * cols).sum() / total)

    top = sorted(
        ((home, away) for home in range(size) for away in range(size)),
        key=lambda score: (-float(values[score[0], score[1]]), score[0], score[1]),
    )[:top_n]
    top_scores = [
        {
            "score": f"{home}-{away}",
            "exact_probability": float(values[home, away] / total),
            "simulated_probability": sampled.get((home, away), 0) / simulations,
            "simulations": sampled.get((home, away), 0),
        }
        for home, away in top
    ]

    return {
        "simulations": simulations,
        "seed": seed,
        "expected_goals_home": exact_xg_home,
        "expected_goals_away": exact_xg_away,
        "outcomes": {
            "home": {"exact": exact_home, "simulated": float(np.mean(home_goals > away_goals))},
            "draw": {"exact": exact_draw, "simulated": float(np.mean(home_goals == away_goals))},
            "away": {"exact": exact_away, "simulated": float(np.mean(home_goals < away_goals))},
        },
        "btts_yes": {
            "exact": exact_btts,
            "simulated": float(np.mean((home_goals > 0) & (away_goals > 0))),
        },
        "over_2_5": {
            "exact": exact_over25,
            "simulated": float(np.mean((home_goals + away_goals) > 2.5)),
        },
        "top_scores": top_scores,
    }
