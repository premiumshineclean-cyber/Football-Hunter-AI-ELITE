"""Value scanner: compares a fitted model (and the sharp market) with the best available price.

Input: a fixtures CSV in football-data.co.uk format (https://www.football-data.co.uk/matches.php,
"fixtures.csv"), which carries Pinnacle prices (PSH/PSD/PSA, P>2.5/P<2.5) and market best prices
(MaxH/MaxD/MaxA, Max>2.5/Max<2.5). Any CSV with those columns works.

    python -m tools.value_scanner data/fixtures.csv --model models/E0.json --div E0

Method (top-down + bottom-up, as the video knowledge base recommends):
  1. fair market probability = Pinnacle price with the margin removed (Shin)
  2. model probability       = Dixon-Coles
  3. final probability       = w * model + (1 - w) * market   (default w = 0.3: trust the market)
  4. EV at the best price; bet only if EV >= min_edge; stake = fractional Kelly with a cap
  5. if model and market disagree by more than 10 points, flag "check news" instead of betting

Fallback: when a fixture has no Pinnacle prices for a market, the market average (AvgH/AvgD/AvgA,
Avg>2.5/Avg<2.5) is devigged the same way instead. The average is less sharp, so those rows need
an edge of at least 3% (AVG_MIN_EDGE) and get half the stake. Every row says which in price_source.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

try:
    from . import odds as O
    from .dixon_coles import DixonColes
except ImportError:  # run as a script
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tools import odds as O
    from tools.dixon_coles import DixonColes

MARKETS = {
    "1X2": (["PSH", "PSD", "PSA"], ["MaxH", "MaxD", "MaxA"], ["home", "draw", "away"]),
    "OU2.5": (["P>2.5", "P<2.5"], ["Max>2.5", "Max<2.5"], ["over_2.5", "under_2.5"]),
}
# fallback fair-price columns when Pinnacle is missing
AVG_COLS = {
    "1X2": ["AvgH", "AvgD", "AvgA"],
    "OU2.5": ["Avg>2.5", "Avg<2.5"],
}
AVG_MIN_EDGE = 0.03  # the average is less sharp than Pinnacle: demand more edge ...
AVG_STAKE_MULT = 0.5  # ... and bet half as much


def _has(fx, cols: list[str]) -> bool:
    return all(c in fx and pd.notna(fx[c]) for c in cols)


def model_probs(model: DixonColes, home: str, away: str) -> dict:
    r = model.predict(home, away)
    over = r["totals"]["over_2.5"]
    return {**r["1x2"], "over_2.5": over, "under_2.5": 1 - over}


def scan(
    fixtures: pd.DataFrame,
    model: DixonColes | None = None,
    weight: float = 0.3,
    min_edge: float = 0.02,
    bankroll: float = 1000.0,
    profile: str = "standard",
    disagree: float = 0.10,
    method: str = "shin",
) -> pd.DataFrame:
    frac, cap = O.RISK_PROFILES[profile]
    rows = []
    for _, fx in fixtures.iterrows():
        mp = None
        if model is not None:
            try:
                mp = model_probs(model, fx["HomeTeam"], fx["AwayTeam"])
            except KeyError:
                mp = None  # promoted team etc.: market only
        for mkt, (sharp_cols, best_cols, names) in MARKETS.items():
            if not _has(fx, best_cols):
                continue
            if _has(fx, sharp_cols):
                source, fair_cols, edge_min, mult = "pinnacle", sharp_cols, min_edge, 1.0
            elif _has(fx, AVG_COLS[mkt]):
                source, fair_cols = "avg", AVG_COLS[mkt]
                edge_min, mult = max(min_edge, AVG_MIN_EDGE), AVG_STAKE_MULT
            else:
                continue
            fair = O.devig([float(fx[c]) for c in fair_cols], method)
            for k, name in enumerate(names):
                p_mkt = fair[k]
                p_mod = mp[name] if mp else None
                p = p_mkt if p_mod is None else weight * p_mod + (1 - weight) * p_mkt
                best = float(fx[best_cols[k]])
                e = O.ev(best, p)
                flag = ""
                if p_mod is not None and abs(p_mod - p_mkt) > disagree:
                    flag = "CHECK NEWS: model and market disagree"
                bet = e >= edge_min and not flag
                rows.append(
                    {
                        "date": fx.get("Date", ""),
                        "div": fx.get("Div", ""),
                        "match": f"{fx['HomeTeam']} v {fx['AwayTeam']}",
                        "market": mkt,
                        "selection": name,
                        "p_market": round(p_mkt, 4),
                        "p_model": None if p_mod is None else round(p_mod, 4),
                        "p_final": round(p, 4),
                        "fair_odds": round(1 / p, 3),
                        "best_odds": best,
                        "edge_pct": round(100 * e, 2),
                        "stake": round(
                            mult * O.stake(best, p, bankroll, frac, cap, edge_min), 2
                        )
                        if bet
                        else 0.0,
                        "flag": flag,
                        "price_source": source,
                    }
                )
    out = pd.DataFrame(rows)
    if not out.empty:
        out = out.sort_values("edge_pct", ascending=False)
    return out


def _cli() -> None:
    ap = argparse.ArgumentParser(
        prog="value_scanner",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("fixtures")
    ap.add_argument("--model")
    ap.add_argument("--div", help="only this division code, e.g. E0")
    ap.add_argument(
        "--weight", type=float, default=0.3, help="model weight in the blend (0-1)"
    )
    ap.add_argument("--min-edge", type=float, default=0.02)
    ap.add_argument("--bankroll", type=float, default=1000)
    ap.add_argument("--profile", choices=sorted(O.RISK_PROFILES), default="standard")
    ap.add_argument("--out", help="write all rows to this CSV")
    a = ap.parse_args()
    fx = pd.read_csv(a.fixtures, encoding_errors="replace")
    if a.div:
        fx = fx[fx["Div"] == a.div]
    model = DixonColes.load(a.model) if a.model else None
    res = scan(fx, model, a.weight, a.min_edge, a.bankroll, a.profile)
    if a.out:
        res.to_csv(a.out, index=False)
    bets = res[res["stake"] > 0] if not res.empty else res
    flags = res[res["flag"] != ""] if not res.empty else res
    print(
        f"{len(res)} prices checked, {len(bets)} value bets, {len(flags)} need a news check"
    )
    if len(bets):
        print(bets.drop(columns=["flag"]).to_string(index=False))
    if len(flags):
        print("\nCheck team news before acting:")
        print(
            flags[["match", "selection", "p_market", "p_model"]].to_string(index=False)
        )


if __name__ == "__main__":
    _cli()
