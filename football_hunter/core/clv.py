"""Closing-line value (MO_MASTER_PLAN.md 3.6).

Two views of the same idea, both "per unit staked":

clv_from_fair_probability(odds_taken, p_close)
    odds_taken * p_close - 1, where p_close is the devigged Pinnacle closing probability.
    This is the expected value of the bet measured at the close, and the definition the
    existing track record (football_hunter/track_record.py) already uses. Preferred.

clv_from_odds(odds_taken, closing_odds)
    odds_taken / closing_odds - 1: the simple price-ratio form, for when only a closing
    price (no full market to devig) is available.

Positive = we beat the closing line, zero = matched it, negative = the line moved against us.
"""
from __future__ import annotations

import math


def _odds(value: float, name: str) -> None:
    if not (isinstance(value, (int, float)) and math.isfinite(value) and value > 1.0):
        raise ValueError(f"{name} must be finite decimal odds > 1, got {value!r}")


def clv_from_fair_probability(odds_taken: float, p_close: float) -> float:
    _odds(odds_taken, "odds_taken")
    if not (isinstance(p_close, (int, float)) and math.isfinite(p_close) and 0.0 < p_close < 1.0):
        raise ValueError(f"p_close must be in (0, 1), got {p_close!r}")
    return odds_taken * p_close - 1.0


def clv_from_odds(odds_taken: float, closing_odds: float) -> float:
    _odds(odds_taken, "odds_taken")
    _odds(closing_odds, "closing_odds")
    return odds_taken / closing_odds - 1.0
