"""Odds conversion and the betting arithmetic the tools need.

Every formula that the app also uses is imported from ``football_hunter.core`` (one implementation):
de-margining (``devig``), expected value, edge, Kelly sizing and closing-line value. What lives here is
only conversion between odds formats and a few small conveniences.

Methods for ``devig``: multiplicative (= proportional), additive, power, shin, odds_ratio.
"""

from __future__ import annotations

import argparse
import importlib
from fractions import Fraction

from football_hunter.core import clv as _clv
from football_hunter.core import value as _value

# core/__init__ re-exports a `devig` function that shadows the submodule name
_devig = importlib.import_module("football_hunter.core.devig")

DevigMethod = _devig.DevigMethod
overround = _devig.overround
expected_value = _value.expected_value
edge = _value.edge
kelly_fraction = _value.kelly_fraction
suggested_stake = _value.suggested_stake
clv_from_fair_probability = _clv.clv_from_fair_probability
clv_from_odds = _clv.clv_from_odds


def devig(odds: list[float], method: str = "power") -> list[float]:
    """Fair probabilities for one market (same order as ``odds``), summing to 1."""
    return _devig.devig([float(o) for o in odds], method)


def fair_odds(odds: list[float], method: str = "power") -> list[float]:
    return [1.0 / p for p in devig(odds, method)]


def margin(odds: list[float]) -> float:
    """Bookmaker margin as a fraction (0.05 = 5 %); same as core ``overround``."""
    return overround(odds)


def implied_probability(decimal_odds: float) -> float:
    if decimal_odds <= 1.0:
        raise ValueError("decimal odds must be > 1")
    return 1.0 / decimal_odds


def american_to_decimal(american: float) -> float:
    if american == 0 or -100 < american < 100:
        raise ValueError("American odds are <= -100 or >= +100")
    return 1.0 + (american / 100.0 if american > 0 else 100.0 / -american)


def decimal_to_american(decimal_odds: float) -> float:
    if decimal_odds <= 1.0:
        raise ValueError("decimal odds must be > 1")
    return (
        (decimal_odds - 1.0) * 100.0
        if decimal_odds >= 2.0
        else -100.0 / (decimal_odds - 1.0)
    )


def fractional_to_decimal(text: str) -> float:
    num, _, den = text.partition("/")
    return 1.0 + float(Fraction(int(num), int(den or 1)))


def decimal_to_fractional(decimal_odds: float, max_den: int = 100) -> str:
    f = Fraction(decimal_odds - 1.0).limit_denominator(max_den)
    return f"{f.numerator}/{f.denominator}"


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description="De-margin a market and show fair odds, EV and Kelly"
    )
    ap.add_argument(
        "odds",
        nargs="+",
        type=float,
        help="decimal odds of one market, e.g. 2.10 3.40 3.60",
    )
    ap.add_argument(
        "--method",
        default="power",
        choices=[m.value for m in DevigMethod] + ["proportional"],
    )
    ap.add_argument(
        "--p",
        type=float,
        help="your probability for the first outcome (adds EV and Kelly)",
    )
    a = ap.parse_args(argv)
    probs = devig(a.odds, a.method)
    print(f"margin {margin(a.odds):.2%}  method {a.method}")
    for o, p in zip(a.odds, probs):
        print(f"  odds {o:6.2f}  fair p {p:6.2%}  fair odds {1 / p:6.2f}")
    if a.p is not None:
        o = a.odds[0]
        print(
            f"EV {expected_value(a.p, o):+.2%}  full Kelly {kelly_fraction(a.p, o):.2%}"
        )


if __name__ == "__main__":
    main()
