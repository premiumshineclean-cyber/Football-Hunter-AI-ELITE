"""Statistics shared across the project."""
from __future__ import annotations

import numpy as np

_MAX_CELLS = 2_000_000  # resample in chunks of at most this many values (16 MB)


def bootstrap_ci(values, n: int = 10_000, seed: int = 0, level: float = 0.95) -> tuple[float, float] | None:
    """Percentile bootstrap interval of the mean (football-quant skill, section 8); None for < 2 values.
    Resamples in chunks so memory stays small however many bets there are."""
    x = np.asarray(values, dtype=float)
    m = len(x)
    if m < 2:
        return None
    rng = np.random.default_rng(seed)
    chunk = max(1, _MAX_CELLS // m)
    means = np.empty(n)
    for start in range(0, n, chunk):
        k = min(chunk, n - start)
        means[start:start + k] = x[rng.integers(0, m, size=(k, m))].mean(axis=1)
    tail = (1 - level) / 2 * 100
    return float(np.percentile(means, tail)), float(np.percentile(means, 100 - tail))
