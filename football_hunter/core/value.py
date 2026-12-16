"""Expected value, edge and fractional-Kelly staking (MO_MASTER_PLAN.md 3.4, 3.5).

    EV    = p * odds - 1               positive = value
    Edge  = p - 1 / odds
    kelly = (p * odds - 1) / (odds - 1)
    stake = bankroll * kelly * 0.25    quarter Kelly
    caps  : 2 % of bankroll per pick, 10 % of bankroll per day

Kelly <= 0 means "no bet": the stake is 0, never negative.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

KELLY_MULTIPLIER = 0.25
MAX_PICK_FRACTION = 0.02
MAX_DAILY_FRACTION = 0.10


def _check(p: float, odds: float) -> None:
    if not (isinstance(p, (int, float)) and math.isfinite(p) and 0.0 < p < 1.0):
        raise ValueError(f"probability must be in (0, 1), got {p!r}")
    if not (isinstance(odds, (int, float)) and math.isfinite(odds) and odds > 1.0):
        raise ValueError(f"decimal odds must be finite and > 1, got {odds!r}")


def expected_value(p: float, odds: float) -> float:
    """EV per unit staked."""
    _check(p, odds)
    return p * odds - 1.0


def edge(p: float, odds: float) -> float:
    """Probability edge over the price's implied probability."""
    _check(p, odds)
    return p - 1.0 / odds


def kelly_fraction(p: float, odds: float) -> float:
    """Full-Kelly fraction of bankroll. May be negative (= no bet); callers clamp."""
    _check(p, odds)
    return (p * odds - 1.0) / (odds - 1.0)


@dataclass(frozen=True)
class Stake:
    amount: float          # suggested stake in bankroll currency, rounded to cents
    fraction: float        # amount / bankroll
    full_kelly: float      # unclamped full-Kelly fraction
    capped_by: str | None  # None | "pick_cap" | "daily_cap" | "no_edge" | "daily_exhausted"


def suggested_stake(p: float, odds: float, bankroll: float, *, staked_today: float = 0.0,
                    kelly_multiplier: float = KELLY_MULTIPLIER, max_pick_fraction: float = MAX_PICK_FRACTION,
                    max_daily_fraction: float = MAX_DAILY_FRACTION) -> Stake:
    """Quarter-Kelly stake, capped at 2 % per pick and at what is left of the 10 % daily budget."""
    if not (math.isfinite(bankroll) and bankroll > 0):
        raise ValueError("bankroll must be positive")
    if staked_today < 0:
        raise ValueError("staked_today cannot be negative")
    if not 0 < kelly_multiplier <= 1:
        raise ValueError("kelly_multiplier must be in (0, 1]")
    full = kelly_fraction(p, odds)
    if full <= 0:
        return Stake(0.0, 0.0, full, "no_edge")
    fraction = full * kelly_multiplier
    capped_by = None
    if fraction > max_pick_fraction:
        fraction, capped_by = max_pick_fraction, "pick_cap"
    daily_left = max(0.0, bankroll * max_daily_fraction - staked_today)
    amount = bankroll * fraction
    if amount > daily_left:
        amount = daily_left
        capped_by = "daily_exhausted" if daily_left == 0 else "daily_cap"
    amount = math.floor(amount * 100) / 100  # never round a cap upwards
    return Stake(amount, amount / bankroll, full, capped_by)
