"""Strength score, tiers and the mandatory display gates (MO_MASTER_PLAN.md 3.7, 3.8).

    strength = 100 * clamp(
          0.45 * norm(EV)
        + 0.20 * agreement            1 - |p_model - p_market| * 4, clamped to [0, 1]
        + 0.15 * data_quality         [0, 1]
        + 0.10 * league_reliability   [0, 1]
        + 0.10 * market_clv_history   [0, 1]
    )

norm(EV) is not pinned down by the plan. Here: EV / EV_FOR_FULL_MARKS clamped to [0, 1],
with EV_FOR_FULL_MARKS = 0.10 (a 10 % edge or more earns the full 0.45). This constant is a
starting point to be tuned by the phase-3 backtest, not a measured value.

Components with no history yet (league reliability, CLV history) should be passed as
NEUTRAL (0.5) rather than guessed.

Tiers: gold >= 75, silver [60, 75), bronze [45, 60), below 45 not shown.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum

W_EV = 0.45
W_AGREEMENT = 0.20
W_DATA_QUALITY = 0.15
W_LEAGUE = 0.10
W_CLV = 0.10
EV_FOR_FULL_MARKS = 0.10
NEUTRAL = 0.5

GOLD_MIN = 75.0
SILVER_MIN = 60.0
BRONZE_MIN = 45.0

MIN_EV = 0.02            # EV must be strictly greater than 2 %
MIN_ODDS = 1.40
MAX_ODDS = 6.00
MAX_PRICE_AGE_MINUTES = 10.0


class Tier(str, Enum):
    GOLD = "gold"
    SILVER = "silver"
    BRONZE = "bronze"


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if x < lo else hi if x > hi else x


def _unit(value: float, name: str) -> float:
    if not (isinstance(value, (int, float)) and math.isfinite(value) and 0.0 <= value <= 1.0):
        raise ValueError(f"{name} must be in [0, 1], got {value!r}")
    return float(value)


def norm_ev(ev: float) -> float:
    if not math.isfinite(ev):
        raise ValueError("ev must be finite")
    return _clamp(ev / EV_FOR_FULL_MARKS)


def agreement(p_model: float | None, p_market: float | None) -> float:
    """1 - |p_model - p_market| * 4, in [0, 1]. Unknown on either side -> NEUTRAL."""
    if p_model is None or p_market is None:
        return NEUTRAL
    return _clamp(1.0 - abs(_unit(p_model, "p_model") - _unit(p_market, "p_market")) * 4.0)


def strength_score(ev: float, *, p_model: float | None, p_market: float | None, data_quality: float,
                   league_reliability: float = NEUTRAL, market_clv_history: float = NEUTRAL) -> float:
    """Strength in [0, 100]."""
    raw = (W_EV * norm_ev(ev)
           + W_AGREEMENT * agreement(p_model, p_market)
           + W_DATA_QUALITY * _unit(data_quality, "data_quality")
           + W_LEAGUE * _unit(league_reliability, "league_reliability")
           + W_CLV * _unit(market_clv_history, "market_clv_history"))
    return 100.0 * _clamp(raw)


def tier_for(strength: float) -> Tier | None:
    if not (math.isfinite(strength) and 0.0 <= strength <= 100.0):
        raise ValueError(f"strength must be in [0, 100], got {strength!r}")
    if strength >= GOLD_MIN:
        return Tier.GOLD
    if strength >= SILVER_MIN:
        return Tier.SILVER
    if strength >= BRONZE_MIN:
        return Tier.BRONZE
    return None


@dataclass(frozen=True)
class Eligibility:
    ok: bool
    low_confidence: bool                  # shown, but flagged: no Pinnacle line behind the probability
    reasons: tuple[str, ...] = field(default=())  # why it is NOT eligible (empty when ok)


def eligibility(*, ev: float, odds: float, data_age_hours: float, max_data_age_hours: float,
                has_pinnacle: bool, price_age_minutes: float) -> Eligibility:
    """Mandatory gates before a pick may be displayed (plan 3.7 and the stale-price rule in 3.8)."""
    reasons = []
    if not ev > MIN_EV:
        reasons.append("ev_below_min")
    if not MIN_ODDS <= odds <= MAX_ODDS:
        reasons.append("odds_out_of_range")
    if not (math.isfinite(data_age_hours) and 0 <= data_age_hours <= max_data_age_hours):
        reasons.append("data_too_old")
    if not (math.isfinite(price_age_minutes) and 0 <= price_age_minutes <= MAX_PRICE_AGE_MINUTES):
        reasons.append("price_too_old")
    return Eligibility(ok=not reasons, low_confidence=not has_pinnacle, reasons=tuple(reasons))
