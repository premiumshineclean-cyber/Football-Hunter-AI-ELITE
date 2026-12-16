"""Dixon-Coles football model with time decay, plus market pricing from a score grid.

Data: any football-data.co.uk league CSV (columns Date, HomeTeam, AwayTeam, FTHG, FTAG).
If your CSV also has expected-goals columns (e.g. from Understat), pass --home-col/--away-col
to fit on xG instead of goals: xG predicts future goals better than goals do.

    python -m tools.dixon_coles fit data/E0.csv --xi 0.0019 --save models/E0.json
    python -m tools.dixon_coles predict models/E0.json Arsenal Chelsea

Every market (1X2, totals, BTTS, Asian handicap) is a sum of cells of one score grid.
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import minimize
import importlib
import sys

try:
    _goals = importlib.import_module("football_hunter.core.goals")
except ModuleNotFoundError:  # run from football/ as "python -m tools.dixon_coles"
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    _goals = importlib.import_module("football_hunter.core.goals")

MAX_GOALS = 10


tau = _goals.tau  # shared maths: football_hunter/core/goals.py
score_grid = _goals.score_grid
asian_handicap = _goals.asian_handicap
_ah_result = _goals._ah_result


def markets(lh: float, la: float, rho: float = 0.0) -> dict:
    g = score_grid(lh, la, rho)
    n = g.shape[0]
    idx = np.add.outer(np.arange(n), np.arange(n))
    home = float(np.tril(g, -1).sum())
    draw = float(np.trace(g))
    away = float(np.triu(g, 1).sum())
    res = {
        "lambda_home": round(lh, 3),
        "lambda_away": round(la, 3),
        "1x2": {"home": home, "draw": draw, "away": away},
        "btts_yes": float(g[1:, 1:].sum()),
        "totals": {
            f"over_{t}": float(g[idx > t].sum()) for t in (0.5, 1.5, 2.5, 3.5, 4.5)
        },
        "top_scores": sorted(
            ((f"{i}-{j}", float(g[i, j])) for i in range(6) for j in range(6)),
            key=lambda x: -x[1],
        )[:6],
        "ah_home": {
            str(ln): asian_handicap(g, ln)
            for ln in (-1.5, -1.0, -0.75, -0.5, -0.25, 0.0, 0.25, 0.5)
        },
    }
    return res


@dataclass
class DixonColes:
    teams: list = field(default_factory=list)
    attack: dict = field(default_factory=dict)
    defence: dict = field(default_factory=dict)
    home_adv: float = 0.25
    rho: float = -0.05
    xi: float = 0.0
    n_matches: int = 0
    fitted_to: str = ""

    def lambdas(self, home: str, away: str) -> tuple[float, float]:
        for t in (home, away):
            if t not in self.attack:
                raise KeyError(
                    f"unknown team {t!r}; known: {', '.join(sorted(self.teams))}"
                )
        lh = math.exp(self.attack[home] + self.defence[away] + self.home_adv)
        la = math.exp(self.attack[away] + self.defence[home])
        return lh, la

    def predict(self, home: str, away: str) -> dict:
        lh, la = self.lambdas(home, away)
        return markets(lh, la, self.rho)

    def save(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(self.__dict__, indent=1))

    @classmethod
    def load(cls, path: str | Path) -> DixonColes:
        return cls(**json.loads(Path(path).read_text()))


def load_matches(
    csv_path: str | Path, home_col: str = "FTHG", away_col: str = "FTAG"
) -> pd.DataFrame:
    df = pd.read_csv(csv_path, encoding_errors="replace")
    need = {"Date", "HomeTeam", "AwayTeam", home_col, away_col}
    miss = need - set(df.columns)
    if miss:
        raise ValueError(f"CSV is missing columns: {sorted(miss)}")
    df = df.dropna(subset=list(need)).copy()
    df["Date"] = pd.to_datetime(df["Date"], dayfirst=True, errors="coerce")
    df = df.dropna(subset=["Date"])
    df = df.rename(columns={home_col: "hg", away_col: "ag"})
    return df[["Date", "HomeTeam", "AwayTeam", "hg", "ag"]].sort_values("Date")


def fit(
    df: pd.DataFrame, xi: float = 0.0019, as_of: pd.Timestamp | None = None
) -> DixonColes:
    """Maximum likelihood fit. xi = time-decay per day (0.0019 ~ half-weight after ~1 year).

    Goals may be non-integer (xG): the Poisson log-likelihood is then a quasi-likelihood.
    """
    as_of = as_of or df["Date"].max()
    df = df[df["Date"] <= as_of]
    teams = sorted(set(df.HomeTeam) | set(df.AwayTeam))
    ix = {t: k for k, t in enumerate(teams)}
    n = len(teams)
    h = df.HomeTeam.map(ix).to_numpy()
    a = df.AwayTeam.map(ix).to_numpy()
    hg = df.hg.to_numpy(float)
    ag = df.ag.to_numpy(float)
    w = np.exp(-xi * (as_of - df.Date).dt.days.to_numpy(float))
    from scipy.special import gammaln

    lg_h, lg_a = gammaln(hg + 1), gammaln(ag + 1)

    def nll(x: np.ndarray) -> float:
        att = x[:n] - x[:n].mean()  # identifiability: mean attack = 0
        de = x[n : 2 * n]
        home, rho = x[2 * n], x[2 * n + 1]
        lh = np.exp(att[h] + de[a] + home)
        la = np.exp(att[a] + de[h])
        ll = hg * np.log(lh) - lh - lg_h + ag * np.log(la) - la - lg_a
        t = np.ones_like(lh)
        m00 = (hg == 0) & (ag == 0)
        m01 = (hg == 0) & (ag == 1)
        m10 = (hg == 1) & (ag == 0)
        m11 = (hg == 1) & (ag == 1)
        t[m00] = 1 - lh[m00] * la[m00] * rho
        t[m01] = 1 + lh[m01] * rho
        t[m10] = 1 + la[m10] * rho
        t[m11] = 1 - rho
        if np.any(t <= 0):
            return 1e12
        return -float(np.sum(w * (ll + np.log(t))))

    x0 = np.concatenate([np.zeros(n), np.zeros(n), [0.25, -0.05]])
    bounds = [(-3, 3)] * (2 * n) + [(-1, 1), (-0.3, 0.3)]
    r = minimize(nll, x0, method="L-BFGS-B", bounds=bounds)
    if not r.success:
        raise RuntimeError(f"fit did not converge: {r.message}")
    att = r.x[:n] - r.x[:n].mean()
    return DixonColes(
        teams=teams,
        attack={t: float(att[ix[t]]) for t in teams},
        defence={t: float(r.x[n + ix[t]]) for t in teams},
        home_adv=float(r.x[2 * n]),
        rho=float(r.x[2 * n + 1]),
        xi=xi,
        n_matches=len(df),
        fitted_to=str(as_of.date()),
    )


def _cli() -> None:
    ap = argparse.ArgumentParser(
        prog="dixon_coles",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fit")
    f.add_argument(
        "csv", nargs="+", help="one or more football-data.co.uk CSVs (same league)"
    )
    f.add_argument("--xi", type=float, default=0.0019)
    f.add_argument("--home-col", default="FTHG")
    f.add_argument("--away-col", default="FTAG")
    f.add_argument("--save", required=True)
    p = sub.add_parser("predict")
    p.add_argument("model")
    p.add_argument("home")
    p.add_argument("away")
    a = ap.parse_args()
    if a.cmd == "fit":
        df = pd.concat([load_matches(c, a.home_col, a.away_col) for c in a.csv])
        m = fit(df, a.xi)
        m.save(a.save)
        print(
            f"fitted {m.n_matches} matches, {len(m.teams)} teams, home={m.home_adv:.3f}, rho={m.rho:.3f}"
        )
    else:
        m = DixonColes.load(a.model)
        r = m.predict(a.home, a.away)
        x = r["1x2"]
        print(f"λ {r['lambda_home']} - {r['lambda_away']}")
        for k in ("home", "draw", "away"):
            print(f"{k:>5}: p={x[k]:.3f} fair={1 / x[k]:.2f}")
        o = r["totals"]["over_2.5"]
        print(f"over 2.5: p={o:.3f} fair={1 / o:.2f} | BTTS: p={r['btts_yes']:.3f}")


if __name__ == "__main__":
    _cli()
