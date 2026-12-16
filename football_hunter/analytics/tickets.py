"""Ticket generation. Only uses candidates with complete, fresh data."""
from dataclasses import dataclass
from itertools import combinations

from football_hunter.analytics.odds import expected_value, fair_odds

# (min leg probability, min leg EV, max leg odds) per risk level
RISK_RULES = {
    "low": dict(min_prob=0.70, min_ev=-0.02, max_odds=1.60),
    "medium": dict(min_prob=0.50, min_ev=0.0, max_odds=2.60),
    "high": dict(min_prob=0.30, min_ev=0.0, max_odds=6.00),
}
MAX_POOL = 14  # cap candidate pool so combination search stays cheap


@dataclass
class Candidate:
    fixture_id: int
    match: str
    league: str
    market: str
    selection: str
    odds: float
    prob: float
    data_age_hours: float
    uncertainty: float = 0.03
    reason: str = ""
    odds_source: str = ""
    market_prob: float | None = None
    movement_pct: float | None = None

    @property
    def ev(self) -> float:
        return expected_value(self.prob, self.odds)

    @property
    def conservative_ev(self) -> float:
        return expected_value(max(self.prob - self.uncertainty, 0.0), self.odds)

    @property
    def market_edge(self) -> float | None:
        return self.prob - self.market_prob if self.market_prob is not None else None

    @property
    def fair(self) -> float:
        return fair_odds(self.prob)


def valid(c: Candidate, max_age_hours: float) -> bool:
    return (c.odds and c.odds > 1.0 and 0 < c.prob < 1 and c.data_age_hours is not None
            and c.data_age_hours <= max_age_hours)


def combined(legs: list[Candidate]) -> tuple[float, float]:
    """Combined odds and probability.

    Legs are from distinct matches (enforced by the generator), so they are treated
    as independent; each leg's probability is lowered by its uncertainty first.
    """
    odds, prob = 1.0, 1.0
    for c in legs:
        odds *= c.odds
        prob *= max(c.prob - c.uncertainty, 0.0)
    return odds, prob


def generate(candidates: list[Candidate], risk: str, size: int, max_age_hours: float = 24,
             top: int = 3) -> list[dict]:
    if size < 1:
        raise ValueError("size must be >= 1")
    rule = RISK_RULES[risk]
    best: dict[int, Candidate] = {}
    for c in candidates:
        if not valid(c, max_age_hours):
            continue
        if c.prob < rule["min_prob"] or c.ev < rule["min_ev"] or c.odds > rule["max_odds"]:
            continue
        cur = best.get(c.fixture_id)  # one selection per match -> no intra-match dependence
        if cur is None or c.ev > cur.ev:
            best[c.fixture_id] = c
    pool = sorted(best.values(), key=lambda c: c.ev, reverse=True)[:MAX_POOL]
    if len(pool) < size:
        return []
    out = []
    for legs in combinations(pool, size):
        odds, prob = combined(list(legs))
        out.append({"legs": list(legs), "odds": odds, "prob": prob,
                    "fair_odds": fair_odds(prob) if prob > 0 else float("inf"),
                    "ev": expected_value(prob, odds), "risk": risk})
    key = (lambda t: t["prob"]) if risk == "low" else (lambda t: t["ev"])
    return sorted(out, key=key, reverse=True)[:top]
