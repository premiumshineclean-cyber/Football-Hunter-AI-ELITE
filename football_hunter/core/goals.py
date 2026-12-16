"""Goal-model maths shared by every goal model in the project (football-quant skill, section 3).

The app's rating model (analytics/models.py) and the toolkit's maximum-likelihood Dixon-Coles
(football/tools/dixon_coles.py) are different estimators of the scoring rates; both turn their rates
into probabilities here: the Dixon-Coles low-score correction, the score grid, the markets read from
it and Asian handicaps. New goal models (bivariate Poisson, ...) belong here too.
"""
from __future__ import annotations

import numpy as np
from scipy.stats import poisson

MAX_GOALS = 10


def tau(h: int, a: int, lh: float, la: float, rho: float) -> float:
    """Dixon-Coles low-score correction for the scoreline h-a."""
    if h == 0 and a == 0:
        return 1 - lh * la * rho
    if h == 0 and a == 1:
        return 1 + lh * rho
    if h == 1 and a == 0:
        return 1 + la * rho
    if h == 1 and a == 1:
        return 1 - rho
    return 1.0


def score_grid(lh: float, la: float, rho: float = 0.0, max_goals: int = MAX_GOALS) -> np.ndarray:
    """P(home=i, away=j) for i, j in 0..max_goals with the correction, renormalised to sum to 1."""
    g = np.outer(poisson.pmf(np.arange(max_goals + 1), lh), poisson.pmf(np.arange(max_goals + 1), la))
    for i in (0, 1):
        for j in (0, 1):
            g[i, j] *= tau(i, j, lh, la, rho)
    return g / g.sum()


def market_probabilities(m: np.ndarray) -> dict[str, dict[str, float]]:
    """1X2, double chance, BTTS, draw-no-bet and over/under 0.5-3.5 from a score grid."""
    n = m.shape[0]
    i, j = np.indices((n, n))
    p = lambda mask: float(m[mask].sum())  # noqa: E731
    home, draw, away = p(i > j), p(i == j), p(i < j)
    out = {
        "1X2": {"home": home, "draw": draw, "away": away},
        "DC": {"1X": home + draw, "X2": draw + away, "12": home + away},
        "BTTS": {"yes": p((i > 0) & (j > 0)), "no": p((i == 0) | (j == 0))},
    }
    if home + away > 0:
        out["DNB"] = {"home": home / (home + away), "away": away / (home + away)}
    for line in (0.5, 1.5, 2.5, 3.5):
        over = p(i + j > line)
        out[f"OU{line}"] = {"over": over, "under": 1 - over}
    return out


def _ah_result(diff: int, line: float) -> float:
    """Return per unit for the home side on a whole/half line: 1 win, 0 push, -1 loss."""
    v = diff + line
    return 1.0 if v > 0 else (0.0 if v == 0 else -1.0)


def asian_handicap(grid: np.ndarray, line: float) -> dict:
    """Probabilities of win/push/lose for the HOME team at an Asian line (e.g. -0.75).

    Quarter lines are split into the two neighbouring lines, half stake each.
    Returns p_win, p_half_win, p_push, p_half_loss, p_loss and the fair decimal odds.
    """
    lines = [line] if (line * 4) % 2 == 0 else [line - 0.25, line + 0.25]
    out = {"win": 0.0, "half_win": 0.0, "push": 0.0, "half_loss": 0.0, "loss": 0.0}
    n = grid.shape[0]
    names = {1.0: "win", 0.5: "half_win", 0.0: "push", -0.5: "half_loss", -1.0: "loss"}
    for i in range(n):
        for j in range(n):
            r = sum(_ah_result(i - j, ln) for ln in lines) / len(lines)
            out[names[r]] += grid[i, j]
    # fair odds o solves EV=0: win*(o-1) + hw*(o-1)/2 - hl/2 - loss = 0
    num = out["win"] + out["half_win"] / 2 + out["half_loss"] / 2 + out["loss"]
    den = out["win"] + out["half_win"] / 2
    out["fair_odds"] = (num / den) if den > 0 else float("inf")
    return out
