"""Internal Elo ratings computed from stored results (replaces the unreachable ClubElo feed).

* Ratings start from a league-tier prior (a promoted or new team is not assumed to be a
  top-flight side), then update after every match with a goal-difference multiplier.
* A team returning after a long break (summer) is pulled part-way back to its tier prior.
* Rating differences become 1X2 probabilities through an ordered-logit model fitted on the
  pre-match ratings of past matches, so probabilities are calibrated on real outcomes
  instead of assumed.
* Everything is walk-forward: a prediction only uses matches played before it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np
from scipy.optimize import minimize

from football_hunter.data.teams import canonical_key

# Starting rating by competition tier (codes shared with football-data.org where they exist).
TIER_START = {
    "PL": 1600, "PD": 1600, "BL1": 1600, "SA": 1600, "FL1": 1600,
    "DED": 1520, "PPL": 1520, "BSA": 1500, "FDUK-B1": 1500, "FDUK-T1": 1480, "FDUK-SC0": 1470,
    "FDUK-G1": 1460, "ELC": 1460, "FDUK-D2": 1450, "FDUK-I2": 1440, "FDUK-SP2": 1440, "FDUK-F2": 1430,
    "FDUK-E2": 1380, "FDUK-E3": 1330, "FDUK-EC": 1280, "FDUK-SC1": 1350,
}
DEFAULT_START = 1450
MIN_GAMES = 8  # ratings need some matches before they say anything


@dataclass
class EloParams:
    k: float = 20.0
    home_advantage: float = 65.0
    break_days: int = 45
    regression: float = 0.2  # share pulled back to the tier prior after a long break


@dataclass
class Match:
    kickoff: datetime
    league_code: str | None
    home: str
    away: str
    hg: int
    ag: int


@dataclass
class EloState:
    params: EloParams
    ratings: dict[str, float] = field(default_factory=dict)
    prior: dict[str, float] = field(default_factory=dict)
    games: dict[str, int] = field(default_factory=dict)
    last: dict[str, datetime] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)

    def _rating(self, team: str, league_code: str | None, when: datetime) -> float:
        key = canonical_key(team)
        if key not in self.ratings:
            start = float(TIER_START.get(league_code or "", DEFAULT_START))
            self.ratings[key], self.prior[key], self.games[key] = start, start, 0
        last = self.last.get(key)
        if last is not None and when - last > timedelta(days=self.params.break_days):
            r = self.params.regression
            self.ratings[key] = (1 - r) * self.ratings[key] + r * self.prior[key]
            self.last[key] = when  # regress once per break
        self.names.setdefault(key, team)
        return self.ratings[key]

    def diff(self, home: str, away: str, league_code: str | None, when: datetime) -> float:
        """Home rating minus away rating, including home advantage."""
        return (self._rating(home, league_code, when) + self.params.home_advantage
                - self._rating(away, league_code, when))

    def update(self, m: Match) -> float:
        """Apply one result; returns the pre-match rating difference."""
        d = self.diff(m.home, m.away, m.league_code, m.kickoff)
        expected = 1 / (1 + 10 ** (-d / 400))
        score = 1.0 if m.hg > m.ag else 0.5 if m.hg == m.ag else 0.0
        gd = abs(m.hg - m.ag)
        mult = 1.0 if gd <= 1 else 1.5 if gd == 2 else (11 + gd) / 8
        delta = self.params.k * mult * (score - expected)
        hk, ak = canonical_key(m.home), canonical_key(m.away)
        self.ratings[hk] += delta
        self.ratings[ak] -= delta
        for key in (hk, ak):
            self.games[key] = self.games.get(key, 0) + 1
            self.last[key] = m.kickoff
        return d

    def known(self, team: str) -> bool:
        return self.games.get(canonical_key(team), 0) >= MIN_GAMES


def _sigmoid(x):
    return 1 / (1 + np.exp(-x))


@dataclass
class OutcomeModel:
    """Ordered logit: P(away)=σ(c1-βd), P(away or draw)=σ(c2-βd)."""
    beta: float = 0.0057
    c1: float = -0.55
    c2: float = 0.60

    def probabilities(self, d: float) -> tuple[float, float, float]:
        latent = self.beta * d
        p_away = float(_sigmoid(self.c1 - latent))
        p_not_home = float(_sigmoid(self.c2 - latent))
        home, draw, away = 1 - p_not_home, max(1e-6, p_not_home - p_away), p_away
        total = home + draw + away
        return home / total, draw / total, away / total


def fit_outcome_model(diffs: list[float], outcomes: list[str]) -> OutcomeModel:
    """Maximum-likelihood ordered logit on (pre-match diff, result) pairs."""
    if len(diffs) < 200:
        return OutcomeModel()
    d: np.ndarray = np.asarray(diffs, dtype=float)
    y: np.ndarray = np.asarray([{"away": 0, "draw": 1, "home": 2}[o] for o in outcomes])

    def nll(theta):
        beta, c1, gap = theta
        c2 = c1 + math.exp(gap)
        p_away = _sigmoid(c1 - beta * d)
        p_not_home = _sigmoid(c2 - beta * d)
        probs = np.where(y == 0, p_away, np.where(y == 1, p_not_home - p_away, 1 - p_not_home))
        return -np.sum(np.log(np.clip(probs, 1e-9, 1)))

    result = minimize(nll, x0=[0.005, -0.5, math.log(1.1)], method="Nelder-Mead",
                      options={"maxiter": 2000, "xatol": 1e-6, "fatol": 1e-6})
    beta, c1, gap = result.x
    return OutcomeModel(float(beta), float(c1), float(c1 + math.exp(gap)))


def outcome(hg: int, ag: int) -> str:
    return "home" if hg > ag else "draw" if hg == ag else "away"


@dataclass
class EloEngine:
    """Ratings after all given matches plus an outcome model fitted on their pre-match diffs."""
    state: EloState
    model: OutcomeModel
    n_matches: int

    @classmethod
    def build(cls, matches: list[Match], params: EloParams | None = None) -> "EloEngine":
        state = EloState(params or EloParams())
        diffs, outs = [], []
        for m in sorted(matches, key=lambda x: x.kickoff):
            seasoned = state.known(m.home) and state.known(m.away)
            d = state.update(m)
            if seasoned:
                diffs.append(d)
                outs.append(outcome(m.hg, m.ag))
        return cls(state, fit_outcome_model(diffs, outs), len(matches))

    def probabilities(self, home: str, away: str, league_code: str | None,
                      when: datetime) -> dict[tuple[str, str], float] | None:
        if not (self.state.known(home) and self.state.known(away)):
            return None
        d = self.state.diff(home, away, league_code, when)
        h, x, a = self.model.probabilities(d)
        return {("1X2", "home"): h, ("1X2", "draw"): x, ("1X2", "away"): a,
                ("DC", "1X"): h + x, ("DC", "X2"): x + a, ("DC", "12"): h + a}

    def table(self, league_teams: set[str] | None = None) -> list[tuple[str, float, int]]:
        rows = [(self.state.names.get(k, k), r, self.state.games.get(k, 0)) for k, r in self.state.ratings.items()
                if self.state.games.get(k, 0) >= MIN_GAMES and (league_teams is None or k in league_teams)]
        return sorted(rows, key=lambda r: r[1], reverse=True)
