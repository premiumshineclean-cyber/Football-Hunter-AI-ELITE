"""R0.2: one de-margining module (football-quant skill, section 2). The old entry points keep their
names but delegate to football_hunter.core.devig; none of them keeps its own solver."""
import inspect
import math

import pytest

from football import tools as _tools  # noqa: F401  (namespace package import check)
from football.tools import odds as TO
from football_hunter.analytics import market as AM
from football_hunter.analytics import odds as AO
import importlib

D = importlib.import_module("football_hunter.core.devig")

MARKETS = [[2.10, 3.40, 3.60], [1.25, 6.50, 12.0], [1.91, 1.91], [1.50, 2.70], [2.05, 3.60, 3.90]]


@pytest.mark.parametrize("odds", MARKETS)
def test_odds_ratio_solves_its_defining_equation(odds):
    p = D.devig(odds, "odds_ratio")
    q = [1 / o for o in odds]
    assert math.isclose(sum(p), 1.0, abs_tol=1e-9)
    c = q[0] * (1 - p[0]) / (p[0] * (1 - q[0]))  # p = q / (c + q - c q)  =>  c = q (1 - p) / (p (1 - q))
    for qi, pi in zip(q, p):
        assert pi == pytest.approx(qi / (c + qi - c * qi), rel=1e-9)
    assert c > 1  # a margin is removed


def test_symmetric_two_way_market_is_even_for_every_method():
    for m in D.DevigMethod:
        assert D.devig([1.91, 1.91], m) == pytest.approx([0.5, 0.5])


def test_proportional_is_the_multiplicative_method():
    assert D.devig([2.1, 3.4, 3.6], "proportional") == D.multiplicative([2.1, 3.4, 3.6])


@pytest.mark.parametrize("odds", MARKETS)
def test_old_entry_points_return_the_core_results(odds):
    assert AO.remove_margin(odds) == pytest.approx(D.multiplicative(odds))
    assert AO.remove_margin(odds, "power") == pytest.approx(D.power(odds))
    probs, z = AM.shin_probabilities(odds)
    core_probs, core_z = D.shin_with_z(odds)
    assert probs == pytest.approx(core_probs) and z == pytest.approx(core_z)
    assert AM.devig(odds) == pytest.approx(D.shin(odds))
    for m in ("multiplicative", "additive", "power", "shin", "odds_ratio"):
        assert TO.devig(odds, m) == pytest.approx(D.devig(odds, m))


def test_no_module_keeps_its_own_solver():
    for mod in (AO, AM, TO):
        src = inspect.getsource(mod)
        assert "sqrt(z * z" not in src and "math.sqrt(z*z" not in src, mod.__name__
        assert "** k" not in src and "**k" not in src, mod.__name__
