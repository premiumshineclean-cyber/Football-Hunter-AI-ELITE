"""Descriptive corner, card and foul statistics, and simple over/under estimates.

Honesty note. On 10,513 real matches a team-average corners model barely beats the league
base rate (Brier ~0.238 either way), so these numbers are **descriptive** — team form and a
sensible expected range — not a claimed edge over the betting market. The over/under
probabilities come from a Poisson on the expected total; they are fair reference figures,
useful for context, never a signal to bet on. Everything is walk-forward where a kick-off
is known: a team's form only uses matches played before the one in question.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

CORNER_LINES = (8.5, 9.5, 10.5, 11.5)
CARD_LINES = (2.5, 3.5, 4.5, 5.5)  # total cards (yellow = 1, red = 2), both teams
MIN_MATCHES = 4
PRIOR_MATCHES = 4.0  # shrinkage towards the league average
DECAY_PER_DAY = 0.003  # recent matches weigh more, same as the goals model


@dataclass
class TeamRate:
    """A team's per-match rate of a stat it produces and concedes (time-weighted)."""
    produced: float
    conceded: float
    matches: int


@dataclass
class StatRates:
    teams: dict[str, TeamRate]
    home_avg: float  # league average produced by the home side
    away_avg: float  # league average produced by the away side

    @property
    def match_avg(self) -> float:
        return self.home_avg + self.away_avg


@dataclass
class Match:
    home: str
    away: str
    home_value: float
    away_value: float
    kickoff: datetime | None = None


def fit_rates(matches: list[Match], now: datetime | None = None, decay: float = DECAY_PER_DAY,
              shrink: float = PRIOR_MATCHES) -> StatRates:
    """Shrunk, time-weighted home/away produced and conceded rates per team."""
    dated = [m.kickoff for m in matches if m.kickoff is not None]
    ref = now or (max(dated) if dated else None)
    wsum = hp = ap = 0.0
    produced: dict[str, float] = {}
    conceded: dict[str, float] = {}
    weight: dict[str, float] = {}
    counts: dict[str, int] = {}
    for m in matches:
        if ref is not None and m.kickoff is not None and decay > 0:
            age = max(0.0, (ref - m.kickoff).total_seconds() / 86400)
            w = math.exp(-decay * age)
        else:
            w = 1.0
        wsum += w
        hp += w * m.home_value
        ap += w * m.away_value
        for team, produced_v, conceded_v in ((m.home, m.home_value, m.away_value),
                                             (m.away, m.away_value, m.home_value)):
            produced[team] = produced.get(team, 0.0) + w * produced_v
            conceded[team] = conceded.get(team, 0.0) + w * conceded_v
            weight[team] = weight.get(team, 0.0) + w
            counts[team] = counts.get(team, 0) + 1
    if wsum <= 0:
        raise ValueError("no matches with this statistic")
    home_avg, away_avg = hp / wsum, ap / wsum
    team_avg = (home_avg + away_avg) / 2
    teams = {}
    for team, w in weight.items():
        teams[team] = TeamRate(
            produced=(produced[team] + shrink * team_avg) / (w + shrink),
            conceded=(conceded[team] + shrink * team_avg) / (w + shrink),
            matches=counts[team])
    return StatRates(teams, home_avg, away_avg)


def expected(rates: StatRates, home: str, away: str) -> tuple[float, float] | None:
    """Expected (home, away) values of the statistic, or None if either side is unseen enough."""
    h, a = rates.teams.get(home), rates.teams.get(away)
    if h is None or a is None or h.matches < MIN_MATCHES or a.matches < MIN_MATCHES:
        return None
    scale_home = rates.home_avg / max(1e-9, (rates.home_avg + rates.away_avg) / 2)
    scale_away = rates.away_avg / max(1e-9, (rates.home_avg + rates.away_avg) / 2)
    exp_home = 0.5 * (h.produced + a.conceded) * scale_home
    exp_away = 0.5 * (a.produced + h.conceded) * scale_away
    return exp_home, exp_away


def _poisson_cdf(k: int, lam: float) -> float:
    total = 0.0
    term = math.exp(-lam)
    for i in range(0, k + 1):
        if i > 0:
            term *= lam / i
        total += term
    return min(1.0, total)


def over_probability(total_lambda: float, line: float) -> float:
    """P(total > line) for an integer total modelled as Poisson(total_lambda)."""
    return max(0.0, 1.0 - _poisson_cdf(math.floor(line), total_lambda))


def over_under(total_lambda: float, lines: tuple[float, ...]) -> dict[float, float]:
    return {line: over_probability(total_lambda, line) for line in lines}
