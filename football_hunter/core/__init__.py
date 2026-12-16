"""Mo Picks core: pure betting mathematics (no I/O, no database, no network).

Every function here implements a formula from MO_MASTER_PLAN.md section 3 and is covered
by tests in tests/core/. Inputs are decimal odds and probabilities in (0, 1).

Modules:
    devig     margin removal: multiplicative, additive, power, shin
    value     expected value, edge, fractional Kelly with per-pick and daily caps
    strength  strength score, tiers and the mandatory display gates
    clv       closing-line value
"""
from football_hunter.core.clv import clv_from_fair_probability, clv_from_odds
from football_hunter.core.devig import DevigMethod, devig, overround
from football_hunter.core.strength import Tier, eligibility, strength_score, tier_for
from football_hunter.core.value import edge, expected_value, kelly_fraction, suggested_stake

__all__ = [
    "DevigMethod", "Tier", "clv_from_fair_probability", "clv_from_odds", "devig", "edge", "eligibility",
    "expected_value", "kelly_fraction", "overround", "strength_score", "suggested_stake", "tier_for",
]
