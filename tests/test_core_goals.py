"""R0.6: one goal-model package (football_hunter/core/goals.py) for the Dixon-Coles correction, the
score grid and the markets derived from it; both models use it and keep no copy."""
import importlib
import inspect
import math

import numpy as np
import pytest

from football.tools import dixon_coles as DC
from football_hunter.analytics import models as M

G = importlib.import_module("football_hunter.core.goals")


def reference_grid(lh, la, rho, n=10):
    g = np.array([[math.exp(-lh) * lh ** i / math.factorial(i) * math.exp(-la) * la ** j / math.factorial(j)
                   for j in range(n + 1)] for i in range(n + 1)])
    g[0, 0] *= 1 - lh * la * rho
    g[0, 1] *= 1 + lh * rho
    g[1, 0] *= 1 + la * rho
    g[1, 1] *= 1 - rho
    return g / g.sum()


@pytest.mark.parametrize("lh,la,rho", [(1.4, 1.1, -0.05), (2.6, 0.7, -0.12), (0.9, 0.9, 0.0)])
def test_score_grid_matches_a_reference_and_both_models_agree(lh, la, rho):
    ref = reference_grid(lh, la, rho)
    assert np.allclose(G.score_grid(lh, la, rho), ref, atol=1e-12)
    assert np.allclose(M.score_matrix(lh, la, rho), ref, atol=1e-12)
    assert np.allclose(DC.score_grid(lh, la, rho), ref, atol=1e-12)
    mk = G.market_probabilities(ref)
    assert mk["1X2"]["draw"] == pytest.approx(np.trace(ref))
    assert sum(mk["1X2"].values()) == pytest.approx(1.0)
    assert DC.markets(lh, la, rho)["1x2"]["draw"] == pytest.approx(mk["1X2"]["draw"])
    assert mk["OU2.5"]["under"] == pytest.approx(ref[np.add.outer(range(11), range(11)) < 2.5].sum())


def test_asian_handicap_level_line_pushes_on_a_draw():
    g = G.score_grid(1.3, 1.3, 0.0)
    ah = G.asian_handicap(g, 0.0)
    assert ah["push"] == pytest.approx(np.trace(g)) and ah["win"] == pytest.approx(ah["loss"])


def test_models_keep_no_copy_of_the_shared_maths():
    for mod in (M, DC):
        src = inspect.getsource(mod)
        assert "1 - lam * mu * rho" not in src and "1 - lh * la * rho" not in src, mod.__name__
        assert "poisson.pmf" not in src, mod.__name__
    assert M.dc_tau is G.tau and DC.tau is G.tau and DC.asian_handicap is G.asian_handicap
