"""Slim Card Builder: build a multi-match card that reaches a target total price.

The honest framing. A total price of 20+ is a **price target, not a prediction**. The
probability of every leg winning together falls roughly as fast as the price rises, so a
20x card is a long shot by construction. What this builder can do is pick, among the
selections that pass the quality filter, the combination that reaches the requested price
with the **highest combined probability** — and refuse to pad a card with weak legs when
the target cannot be reached honestly.

Method. Reaching a price target while keeping probability high is a knapsack problem:
maximise the sum of log-probabilities subject to the sum of log-odds clearing the target.
It is solved with a beam search over quality-filtered candidates, one leg per match (so
legs stay as close to independent as a card allows), each leg's probability first reduced
by its own uncertainty.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from football_hunter.analytics.tickets import Candidate, valid

# Quality gates per profile: how good a single leg must be before it may enter a card.
PROFILES: dict[str, dict] = {
    "conservative": {"min_prob": 0.72, "max_odds": 1.70, "min_ev": -0.02, "label": "🛡️ متحفظ"},
    "balanced": {"min_prob": 0.55, "max_odds": 2.40, "min_ev": 0.0, "label": "⚖️ متوازن"},
    "value": {"min_prob": 0.40, "max_odds": 4.00, "min_ev": 0.03, "label": "💎 صائد القيمة"},
    "high_odds": {"min_prob": 0.30, "max_odds": 7.00, "min_ev": 0.0, "label": "🚀 أسعار عالية"},
    "elite": {"min_prob": 0.60, "max_odds": 3.00, "min_ev": 0.02, "label": "👑 نخبة إحصائية"},
}
MAX_POOL = 40  # candidates considered; the beam keeps the search cheap
BEAM_WIDTH = 240
MAX_LEGS = 20


@dataclass
class Card:
    legs: list[Candidate]
    odds: float
    probability: float  # uncertainty-adjusted, legs treated as independent
    profile: str
    target: float

    @property
    def reached_target(self) -> bool:
        return self.odds >= self.target - 1e-9

    @property
    def fair_odds(self) -> float:
        return 1 / self.probability if self.probability > 0 else float("inf")

    @property
    def expected_value(self) -> float:
        return self.probability * self.odds - 1

    @property
    def one_in(self) -> float:
        """How rare the card is: 1 in N attempts wins, on our own probability estimate."""
        return 1 / self.probability if self.probability > 0 else float("inf")


@dataclass
class _State:
    odds_log: float = 0.0
    prob_log: float = 0.0
    legs: tuple[Candidate, ...] = field(default_factory=tuple)


def eligible(candidates: list[Candidate], profile: str, max_age_hours: float = 24) -> list[Candidate]:
    """Best selection per match that clears the profile's quality gate."""
    rule = PROFILES[profile]
    best: dict[int, Candidate] = {}
    for c in candidates:
        if not valid(c, max_age_hours):
            continue
        adjusted = max(c.prob - c.uncertainty, 0.0)
        if adjusted <= 0 or c.prob < rule["min_prob"] or c.odds > rule["max_odds"] or c.ev < rule["min_ev"]:
            continue
        current = best.get(c.fixture_id)  # one leg per match keeps legs near-independent
        if current is None or c.ev > current.ev:
            best[c.fixture_id] = c
    # Prefer legs that buy the most price for the least probability (best "price efficiency").
    ranked = sorted(best.values(), key=lambda c: (math.log(c.odds) / -math.log(max(c.prob - c.uncertainty, 1e-9))),
                    reverse=True)
    return ranked[:MAX_POOL]


def build(candidates: list[Candidate], target_odds: float, profile: str = "balanced",
          min_legs: int = 2, max_legs: int = 8, max_age_hours: float = 24) -> Card | None:
    """Highest-probability combination reaching ``target_odds``; None when it cannot be reached.

    Never pads: if no honest combination of eligible legs reaches the target, the best
    card that *is* available is returned with ``reached_target`` False, so the caller can
    say so plainly instead of inventing selections.
    """
    if target_odds < 1.01 or min_legs < 1 or max_legs < min_legs or max_legs > MAX_LEGS:
        raise ValueError("invalid card bounds")
    if profile not in PROFILES:
        raise ValueError(f"unknown profile {profile}")
    pool = eligible(candidates, profile, max_age_hours)
    if len(pool) < min_legs:
        return None
    goal = math.log(target_odds)
    # One beam per leg count. Pruning on probability alone would always favour short cards
    # and never reach a high target, so each depth keeps its own best states.
    levels: list[list[_State]] = [[] for _ in range(max_legs + 1)]
    levels[0] = [_State()]
    best_reaching: _State | None = None
    best_any: _State | None = None
    for candidate in pool:
        leg_odds = math.log(candidate.odds)
        leg_prob = math.log(max(candidate.prob - candidate.uncertainty, 1e-9))
        # Descending depth, so each level is read before this candidate writes into it
        # (a candidate can therefore enter a card at most once).
        for k in range(max_legs - 1, -1, -1):
            if not levels[k]:
                continue
            for state in levels[k]:
                new = _State(state.odds_log + leg_odds, state.prob_log + leg_prob, state.legs + (candidate,))
                levels[k + 1].append(new)
                if len(new.legs) < min_legs:
                    continue
                if new.odds_log >= goal:
                    # Reached the target: keep the most probable such card.
                    if best_reaching is None or new.prob_log > best_reaching.prob_log:
                        best_reaching = new
                elif best_any is None or new.odds_log > best_any.odds_log:
                    best_any = new  # closest to the target when it cannot be reached
            levels[k + 1] = sorted(levels[k + 1], key=lambda s: s.prob_log, reverse=True)[:BEAM_WIDTH]
    chosen = best_reaching or best_any
    if chosen is None or not chosen.legs:
        return None
    return Card(list(chosen.legs), math.exp(chosen.odds_log), math.exp(chosen.prob_log), profile, target_odds)


def build_many(candidates: list[Candidate], target_odds: float, profiles: tuple[str, ...] = (),
               **kw) -> list[Card]:
    """One card per requested profile, skipping profiles with nothing eligible."""
    out = []
    for profile in profiles or tuple(PROFILES):
        card = build(candidates, target_odds, profile, **kw)
        if card is not None:
            out.append(card)
    return out
