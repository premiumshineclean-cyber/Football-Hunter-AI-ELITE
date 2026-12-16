"""Dixon-Coles model: stored team ratings -> scoring rates -> market probabilities.

    log lambda_home = mu + home + attack[h] + defence[a]
    log lambda_away = mu +        attack[a] + defence[h]

The low-score correction, the score grid, the markets and Asian handicaps come from
``football_hunter.core.goals`` (shared with the app's rating model); this module only turns stored
ratings into scoring rates. A model file is JSON (see ``DixonColes.to_dict``) in football/models/.

CLI:
    python -m tools.dixon_coles predict models/E0.json Arsenal Chelsea
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from football_hunter.core import goals as G
from football_hunter.data.teams import canonical_key

# Shared maths, re-exported so callers need one import (identity is tested).
tau = G.tau
score_grid = G.score_grid
asian_handicap = G.asian_handicap
MAX_GOALS = G.MAX_GOALS


def markets(
    lh: float, la: float, rho: float = 0.0, max_goals: int = MAX_GOALS
) -> dict[str, dict[str, float]]:
    """Market probabilities from the scoring rates, with lower-case market keys ("1x2", "ou2.5", ...)."""
    return {
        k.lower(): v
        for k, v in G.market_probabilities(G.score_grid(lh, la, rho, max_goals)).items()
    }


@dataclass
class DixonColes:
    teams: list[str] = field(default_factory=list)
    attack: dict[str, float] = field(default_factory=dict)
    defence: dict[str, float] = field(default_factory=dict)
    mu: float = 0.0
    home: float = 0.25
    rho: float = -0.05
    xi: float = 0.0019
    n_matches: int = 0
    fitted_at: str | None = None
    log_likelihood: float | None = None

    def _team(self, name: str) -> str:
        if name in self.attack:
            return name
        key = canonical_key(name)
        for t in self.teams:
            if canonical_key(t) == key:
                return t
        raise KeyError(f"team not in model: {name!r}")

    def knows(self, name: str) -> bool:
        try:
            self._team(name)
            return True
        except KeyError:
            return False

    def rates(self, home: str, away: str) -> tuple[float, float]:
        h, a = self._team(home), self._team(away)
        lh = math.exp(self.mu + self.home + self.attack[h] + self.defence[a])
        la = math.exp(self.mu + self.attack[a] + self.defence[h])
        return lh, la

    def grid(self, home: str, away: str) -> np.ndarray:
        return score_grid(*self.rates(home, away), self.rho)

    def probabilities(self, home: str, away: str) -> dict[str, dict[str, float]]:
        return markets(*self.rates(home, away), self.rho)

    def asian(self, home: str, away: str, line: float) -> dict:
        return asian_handicap(self.grid(home, away), line)

    def to_dict(self) -> dict:
        return {
            k: getattr(self, k)
            for k in (
                "teams",
                "attack",
                "defence",
                "mu",
                "home",
                "rho",
                "xi",
                "n_matches",
                "fitted_at",
                "log_likelihood",
            )
        }

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), indent=1, ensure_ascii=False))
        return p

    @classmethod
    def load(cls, path: str | Path) -> DixonColes:
        data = json.loads(Path(path).read_text())
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description="Dixon-Coles predictions from a stored model file"
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("predict", help="market probabilities for one match")
    p.add_argument("model")
    p.add_argument("home")
    p.add_argument("away")
    a = ap.parse_args(argv)
    model = DixonColes.load(a.model)
    lh, la = model.rates(a.home, a.away)
    mk = model.probabilities(a.home, a.away)
    print(f"{a.home} v {a.away}: expected goals {lh:.2f} - {la:.2f}")
    for market in ("1x2", "ou2.5", "btts"):
        print(
            f"  {market}: " + "  ".join(f"{k} {v:.1%}" for k, v in mk[market].items())
        )


if __name__ == "__main__":
    main()
