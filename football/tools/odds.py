"""Odds maths: implied probability, margin removal (devig), EV, edge, Kelly staking.

Pure standard library, so it runs anywhere. Every function works with decimal odds.

Quick use:
    python -m tools.odds devig 2.10 3.40 3.60 --method shin
    python -m tools.odds ev 2.25 --p 0.48
    python -m tools.odds kelly 2.25 --p 0.48 --bankroll 1000 --profile conservative
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

try:
    import importlib
    _core = importlib.import_module("football_hunter.core.devig")
except ModuleNotFoundError:  # run from football/ as "python -m tools.odds": add the repo root
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import importlib
    _core = importlib.import_module("football_hunter.core.devig")

__all__ = [
    "american_to_decimal",
    "break_even",
    "clv",
    "decimal_to_american",
    "devig",
    "edge",
    "ev",
    "implied",
    "kelly_fraction",
    "overround",
    "stake",
]


def american_to_decimal(a: float) -> float:
    """-110 -> 1.909, +250 -> 3.5"""
    if a == 0:
        raise ValueError("American odds cannot be 0")
    return 1 + (a / 100 if a > 0 else 100 / -a)


def decimal_to_american(d: float) -> float:
    if d <= 1:
        raise ValueError("Decimal odds must be > 1")
    return (d - 1) * 100 if d >= 2 else -100 / (d - 1)


def implied(odds: float) -> float:
    """Raw implied probability (still includes the bookmaker margin)."""
    if odds <= 1:
        raise ValueError("Decimal odds must be > 1")
    return 1 / odds


def break_even(odds: float) -> float:
    """Win rate needed to break even at these odds (same as implied)."""
    return implied(odds)


def overround(odds: Sequence[float]) -> float:
    """Sum of implied probabilities minus 1 (0.05 = 5% margin)."""
    return sum(implied(o) for o in odds) - 1


METHODS = [m.value for m in _core.DevigMethod]


def devig(odds: Sequence[float], method: str = "shin") -> list[float]:
    """Fair (no-margin) probabilities for one market. All outcomes of the market must be given.
    Delegates to football_hunter.core.devig, the project's only de-margining module."""
    if len(odds) < 2:
        raise ValueError("Give every outcome of the market (at least 2 prices)")
    for o in odds:
        implied(o)
    if method not in METHODS and method != "proportional":
        raise ValueError(f"method must be one of {sorted(METHODS)}")
    return _core.devig(list(odds), method)


def ev(odds: float, p: float) -> float:
    """Expected value per 1 unit staked: p*odds - 1."""
    return p * odds - 1


def edge(odds: float, p: float) -> float:
    """Same as ev(); kept as a separate name because videos use both words."""
    return ev(odds, p)


def kelly_fraction(odds: float, p: float) -> float:
    """Full Kelly: (b*p - q)/b with b = odds-1. Never negative."""
    b = odds - 1
    if b <= 0:
        return 0.0
    return max(0.0, (b * p - (1 - p)) / b)


RISK_PROFILES = {
    # fraction of Kelly, hard cap as share of bankroll per bet
    "conservative": (0.125, 0.01),
    "standard": (0.25, 0.02),
    "aggressive": (0.5, 0.03),
}


def stake(
    odds: float,
    p: float,
    bankroll: float,
    fraction: float = 0.25,
    cap: float = 0.02,
    min_edge: float = 0.02,
) -> float:
    """Fractional-Kelly stake with a cap and a minimum edge filter. Returns 0 when no bet."""
    if ev(odds, p) < min_edge:
        return 0.0
    f = kelly_fraction(odds, p) * fraction
    return round(bankroll * min(f, cap), 2)


def clv(odds_taken: float, close_fair_prob: float) -> float:
    """Closing line value vs the no-vig closing probability: odds_taken * p_close - 1.

    Positive = you beat the close. Use the Pinnacle closing price, devigged.
    """
    return odds_taken * close_fair_prob - 1


def _cli() -> None:
    ap = argparse.ArgumentParser(
        prog="odds",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("devig", help="fair probabilities of a market")
    d.add_argument("odds", type=float, nargs="+")
    d.add_argument("--method", default="shin", choices=sorted(METHODS + ["proportional"]))
    e = sub.add_parser("ev", help="expected value of a bet")
    e.add_argument("odds", type=float)
    e.add_argument("--p", type=float, required=True)
    k = sub.add_parser("kelly", help="fractional Kelly stake")
    k.add_argument("odds", type=float)
    k.add_argument("--p", type=float, required=True)
    k.add_argument("--bankroll", type=float, default=1000)
    k.add_argument("--profile", choices=sorted(RISK_PROFILES), default="standard")
    a = ap.parse_args()
    if a.cmd == "devig":
        fair = devig(a.odds, a.method)
        print(f"margin: {overround(a.odds):.2%}")
        for o, p in zip(a.odds, fair):
            print(f"{o:>7.3f}  fair p={p:.4f}  fair odds={1 / p:.3f}")
    elif a.cmd == "ev":
        print(
            f"EV per unit: {ev(a.odds, a.p):+.4f}  (break-even p={break_even(a.odds):.4f})"
        )
    else:
        frac, cap = RISK_PROFILES[a.profile]
        s = stake(a.odds, a.p, a.bankroll, frac, cap)
        print(f"full Kelly={kelly_fraction(a.odds, a.p):.4f}  stake={s} ({a.profile})")


if __name__ == "__main__":
    _cli()
