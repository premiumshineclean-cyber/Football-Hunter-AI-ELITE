"""Margin removal (devig): turn a bookmaker's prices into fair probabilities that sum to 1.

MO_MASTER_PLAN.md 3.1. The true probability comes from the sharp (Pinnacle) line after
devig; other books are only "the price we would bet at".

Methods
-------
multiplicative  p_i = q_i / sum(q)                 simplest; fallback
additive        p_i = q_i - (sum(q) - 1) / n       balanced two-way markets
power           p_i = q_i ** k, sum(p) = 1         default for 1X2 (corrects longshot bias)
shin            Shin (1993) insider-trading model  comparison / validation
odds_ratio      p_i = q_i / (c + q_i - c q_i)      Cheung (2015); sum(p) = 1 fixes c

"proportional" is accepted as another name for multiplicative. This is the project's only
de-margining implementation (football-quant skill, section 2): analytics/odds.py,
analytics/market.py and football/tools/odds.py delegate here.

where q_i = 1 / odds_i are the raw implied probabilities.
"""
from __future__ import annotations

import math
from enum import Enum


class DevigMethod(str, Enum):
    MULTIPLICATIVE = "multiplicative"
    ADDITIVE = "additive"
    POWER = "power"
    SHIN = "shin"
    ODDS_RATIO = "odds_ratio"


_TOLERANCE = 1e-12
_ITERATIONS = 200


def _implied(odds: list[float]) -> list[float]:
    if len(odds) < 2:
        raise ValueError("a market needs at least two outcomes")
    out = []
    for o in odds:
        if not isinstance(o, (int, float)) or not math.isfinite(o) or o <= 1.0:
            raise ValueError(f"decimal odds must be finite and > 1, got {o!r}")
        out.append(1.0 / o)
    return out


def overround(odds: list[float]) -> float:
    """Bookmaker margin: sum of implied probabilities minus 1 (0.05 = 5 %)."""
    return sum(_implied(odds)) - 1.0


def multiplicative(odds: list[float]) -> list[float]:
    q = _implied(odds)
    total = sum(q)
    return [p / total for p in q]


def additive(odds: list[float]) -> list[float]:
    """Subtract the margin equally. Can push a long shot to <= 0; then fall back to multiplicative."""
    q = _implied(odds)
    share = (sum(q) - 1.0) / len(q)
    out = [p - share for p in q]
    if min(out) <= 0.0:
        return multiplicative(odds)
    return out


def power(odds: list[float]) -> list[float]:
    """Find k with sum(q_i ** k) = 1 by bisection (k > 1 when there is a margin)."""
    q = _implied(odds)
    total = sum(q)
    if abs(total - 1.0) < _TOLERANCE:
        return list(q)
    # sum(q^k) is strictly decreasing in k for q in (0, 1); bracket the root.
    lo, hi = 1e-6, 1.0
    while sum(p ** hi for p in q) > 1.0:
        lo, hi = hi, hi * 2
        if hi > 1e6:
            raise ValueError("power devig did not converge")
    for _ in range(_ITERATIONS):
        k = (lo + hi) / 2
        if sum(p ** k for p in q) > 1.0:
            lo = k
        else:
            hi = k
        if hi - lo < _TOLERANCE:
            break
    k = (lo + hi) / 2
    out = [p ** k for p in q]
    s = sum(out)
    return [p / s for p in out]  # remove the last ~1e-12 of bisection error


def shin(odds: list[float]) -> list[float]:
    """Shin (1993): p_i(z) = (sqrt(z^2 + 4(1-z) q_i^2 / Q) - z) / (2(1-z)), solve sum p_i = 1 for z."""
    return shin_with_z(odds)[0]


def shin_with_z(odds: list[float]) -> tuple[list[float], float]:
    """Shin probabilities and the estimated share of insider money ``z``."""
    q = _implied(odds)
    big_q = sum(q)
    if big_q <= 1.0:  # no margin (or a negative one): nothing for insiders to explain
        return [p / big_q for p in q], 0.0

    def probs(z: float) -> list[float]:
        return [(math.sqrt(z * z + 4.0 * (1.0 - z) * p * p / big_q) - z) / (2.0 * (1.0 - z)) for p in q]

    lo, hi = 0.0, 0.5
    for _ in range(_ITERATIONS):
        mid = (lo + hi) / 2
        if sum(probs(mid)) > 1.0:
            lo = mid
        else:
            hi = mid
        if hi - lo < _TOLERANCE:
            break
    z = (lo + hi) / 2
    out = probs(z)
    s = sum(out)
    return [p / s for p in out], z


def odds_ratio(odds: list[float]) -> list[float]:
    """Find c with sum(q_i / (c + q_i - c q_i)) = 1; c > 1 when there is a margin."""
    q = _implied(odds)
    if sum(q) <= 1.0:
        return multiplicative(odds)

    def excess(c: float) -> float:
        return sum(x / (c + x - c * x) for x in q) - 1.0

    lo, hi = 1.0, 2.0
    while excess(hi) > 0:
        lo, hi = hi, hi * 2
    for _ in range(_ITERATIONS):
        mid = math.sqrt(lo * hi)
        if excess(mid) > 0:
            lo = mid
        else:
            hi = mid
        if hi / lo - 1 < _TOLERANCE:
            break
    c = math.sqrt(lo * hi)
    p = [x / (c + x - c * x) for x in q]
    total = sum(p)
    return [x / total for x in p]


_METHODS = {
    DevigMethod.MULTIPLICATIVE: multiplicative,
    DevigMethod.ADDITIVE: additive,
    DevigMethod.POWER: power,
    DevigMethod.SHIN: shin,
    DevigMethod.ODDS_RATIO: odds_ratio,
}
_ALIASES = {"proportional": DevigMethod.MULTIPLICATIVE}


def devig(odds: list[float], method: DevigMethod | str = DevigMethod.POWER) -> list[float]:
    """Fair probabilities (same order as ``odds``), each in (0, 1), summing to 1.

    Power is the default (plan 3.1: default for 1X2).
    """
    try:
        fn = _METHODS[_ALIASES.get(method) or DevigMethod(method)]
    except ValueError as exc:
        raise ValueError(f"unknown devig method {method!r}") from exc
    return fn(odds)
