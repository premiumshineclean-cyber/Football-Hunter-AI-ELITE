"""Statistical models: Dixon-Coles style Poisson scoreline model and Elo."""
from dataclasses import dataclass, field
from datetime import datetime
from typing import NamedTuple

import numpy as np
import importlib

_goals = importlib.import_module("football_hunter.core.goals")

MAX_GOALS = 10
MIN_MATCHES = 5  # minimum matches per team before a prediction is allowed


class InsufficientData(Exception):
    pass


class Result(NamedTuple):
    """One finished match. Kick-off and shots on target are optional extras."""
    home: str
    away: str
    hg: int
    ag: int
    kickoff: datetime | None = None
    hst: int | None = None  # home shots on target
    ast: int | None = None  # away shots on target
    score_available_at: datetime | None = None
    shots_available_at: datetime | None = None


@dataclass
class TeamRatings:
    attack: dict[str, float] = field(default_factory=dict)
    defence: dict[str, float] = field(default_factory=dict)
    matches: dict[str, int] = field(default_factory=dict)
    home_adv: float = 1.0
    league_avg: float = 1.35  # goals per team per match
    home_avg: float | None = None  # (time-weighted) home goals per match
    away_avg: float | None = None
    shots_used: int = 0  # matches whose shots on target informed the ratings


# Settings tuned walk-forward on the 2024-25 season of 17 European leagues and confirmed
# on the 7,600 matches played after July 2025 (scripts/evaluate_models.py):
#   1X2 log loss 1.0147 -> 1.0090 and over/under 2.5 log loss 0.6901 -> 0.6858 against the
#   previous unweighted goals-only ratings. The closing market remains better (0.987 / 0.675).
DECAY_PER_DAY = 0.003  # a match a year old counts about a third of one played today
GOALS_WEIGHT = 0.4  # the rest of the scoring signal comes from shots on target
PRIOR_MATCHES = 2.0  # shrinkage towards an average team, in (weighted) matches
_ITERATIONS = 30


def fit_ratings(results: list, shrink: float = PRIOR_MATCHES, *, now: datetime | None = None,
                decay: float = DECAY_PER_DAY, goals_weight: float = GOALS_WEIGHT) -> TeamRatings:
    """Opponent-adjusted attack/defence strengths from finished results.

    ``results`` holds :class:`Result` rows or plain ``(home, away, hg, ag)`` tuples.

    * Weighted Poisson maximum likelihood (fixed-point iterations), so beating strong teams
      counts more than beating weak ones.
    * Recent matches weigh more: weight = exp(-decay x age in days), when kick-offs are known.
    * Goals are noisy, so the scoring signal blends goals with shots on target converted at
      the league's goals-per-shot-on-target rate, when shots are known.
    * Every team is shrunk towards average by ``shrink`` pseudo-matches.
    """
    rows = [r if isinstance(r, Result) else Result(*r) for r in results]
    if not rows:
        raise InsufficientData("no results")
    teams: dict[str, int] = {}
    for r in rows:
        teams.setdefault(r.home, len(teams))
        teams.setdefault(r.away, len(teams))
    n = len(teams)
    hi = np.array([teams[r.home] for r in rows])
    ai = np.array([teams[r.away] for r in rows])
    hg = np.array([r.hg for r in rows], dtype=float)
    ag = np.array([r.ag for r in rows], dtype=float)
    dated = [r.kickoff for r in rows if r.kickoff is not None]
    if decay > 0 and len(dated) == len(rows):
        ref = now or max(dated)
        age = np.array([max(0.0, (ref - r.kickoff).total_seconds() / 86400) for r in rows])  # type: ignore[operator]
        w = np.exp(-decay * age)
    else:
        w = np.ones(len(rows))
    if np.sum(w * (hg + ag)) <= 0:
        raise InsufficientData("league goal average is zero")
    th, ta = hg, ag
    hst = np.array([np.nan if r.hst is None else r.hst for r in rows], dtype=float)
    ast = np.array([np.nan if r.ast is None else r.ast for r in rows], dtype=float)
    has_shots = ~np.isnan(hst) & ~np.isnan(ast)
    if goals_weight < 1 and has_shots.any():
        shots = np.sum(w[has_shots] * (hst[has_shots] + ast[has_shots]))
        if shots > 0:
            conversion = np.sum(w[has_shots] * (hg[has_shots] + ag[has_shots])) / shots
            th = np.where(has_shots, goals_weight * hg + (1 - goals_weight) * conversion * np.nan_to_num(hst), hg)
            ta = np.where(has_shots, goals_weight * ag + (1 - goals_weight) * conversion * np.nan_to_num(ast), ag)
    home_avg = float(np.sum(w * hg) / np.sum(w))
    away_avg = float(np.sum(w * ag) / np.sum(w))
    if home_avg <= 0 or away_avg <= 0:
        raise InsufficientData("one side never scores in this league")
    scored = np.bincount(hi, w * th, n) + np.bincount(ai, w * ta, n)
    conceded = np.bincount(hi, w * ta, n) + np.bincount(ai, w * th, n)
    attack, defence = np.ones(n), np.ones(n)
    for _ in range(_ITERATIONS):
        expected_for = np.bincount(hi, w * home_avg * defence[ai], n) + np.bincount(ai, w * away_avg * defence[hi], n)
        attack = (scored + shrink) / (expected_for + shrink)
        expected_against = np.bincount(hi, w * away_avg * attack[ai], n) + np.bincount(ai, w * home_avg * attack[hi], n)
        defence = (conceded + shrink) / (expected_against + shrink)
    games = np.bincount(hi, minlength=n) + np.bincount(ai, minlength=n)
    names = list(teams)
    return TeamRatings(
        attack={t: float(attack[i]) for i, t in enumerate(names)},
        defence={t: float(defence[i]) for i, t in enumerate(names)},
        matches={t: int(games[i]) for i, t in enumerate(names)},
        home_adv=home_avg / away_avg, league_avg=(home_avg + away_avg) / 2,
        home_avg=home_avg, away_avg=away_avg, shots_used=int(has_shots.sum()) if goals_weight < 1 else 0)


def expected_goals(r: TeamRatings, home: str, away: str) -> tuple[float, float]:
    for t in (home, away):
        if r.matches.get(t, 0) < MIN_MATCHES:
            raise InsufficientData(f"not enough matches for {t}")
    if r.home_avg is not None and r.away_avg is not None:
        return (float(r.home_avg * r.attack[home] * r.defence[away]),
                float(r.away_avg * r.attack[away] * r.defence[home]))
    ha = np.sqrt(r.home_adv)
    lam = r.league_avg * r.attack[home] * r.defence[away] * ha
    mu = r.league_avg * r.attack[away] * r.defence[home] / ha
    return float(lam), float(mu)


dc_tau = _goals.tau  # the shared Dixon-Coles correction (football_hunter/core/goals.py)
market_probabilities = _goals.market_probabilities


def score_matrix(lam: float, mu: float, rho: float = -0.05) -> np.ndarray:
    """Joint scoreline probabilities with Dixon-Coles low-score correction."""
    return _goals.score_grid(lam, mu, rho, MAX_GOALS)


def predict_match(r: TeamRatings, home: str, away: str, rho: float = -0.05):
    lam, mu = expected_goals(r, home, away)
    m = score_matrix(lam, mu, rho)
    return {"xg_home": lam, "xg_away": mu, "markets": market_probabilities(m), "matrix": m}


def elo_expected(ra: float, rb: float, home_bonus: float = 60.0) -> float:
    return 1 / (1 + 10 ** ((rb - (ra + home_bonus)) / 400))


def elo_update(ra: float, rb: float, hg: int, ag: int, k: float = 20.0) -> tuple[float, float]:
    exp = elo_expected(ra, rb)
    score = 1.0 if hg > ag else 0.5 if hg == ag else 0.0
    gd = abs(hg - ag)
    mult = 1.0 if gd <= 1 else 1.5 if gd == 2 else (11 + gd) / 8
    delta = k * mult * (score - exp)
    return ra + delta, rb - delta


def simulate_ticket(probs: list[float], n: int = 100_000, seed: int = 0) -> float:
    """Monte Carlo estimate of all-legs-win probability for independent legs."""
    rng = np.random.default_rng(seed)
    return float((rng.random((n, len(probs))) < np.array(probs)).all(axis=1).mean())
