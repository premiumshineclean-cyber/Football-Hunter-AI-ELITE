"""Bootstrap 95% intervals (football-quant skill, 8): one implementation, memory-bounded."""
import importlib
import inspect

import numpy as np

from football_hunter import unibet_edge as U
from football_hunter.analytics import backtest as B

ST = importlib.import_module("football_hunter.core.stats")


def test_interval_brackets_the_mean_and_is_reproducible():
    x = np.random.default_rng(1).normal(0.02, 1.0, 500)
    lo, hi = ST.bootstrap_ci(x)
    assert lo < x.mean() < hi and ST.bootstrap_ci(x) == (lo, hi)
    assert ST.bootstrap_ci([1.0]) is None


def test_large_samples_do_not_build_one_huge_array():
    x = np.random.default_rng(2).normal(0, 1, 200_000)
    lo, hi = ST.bootstrap_ci(x, n=2_000)   # a single 2,000 x 200,000 draw would need 3.2 GB
    assert lo < hi and abs((lo + hi) / 2) < 0.01


def test_backtest_and_unibet_edge_use_it():
    assert B.bootstrap_ci is ST.bootstrap_ci
    assert "default_rng" not in inspect.getsource(U)
