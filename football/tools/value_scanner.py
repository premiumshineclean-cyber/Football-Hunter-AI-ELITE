"""Value scanner: Pinnacle's de-margined price (and an optional model) against the best price on offer.

For each fixture row of a football-data.co.uk ``fixtures.csv`` it prices 1X2 and over/under 2.5:

    p_fair   Pinnacle closing-quality price de-margined with ``devig`` (falls back to the market average)
    p_model  Dixon-Coles probability when a model is given and knows both teams, else None
    p_final  model_weight * p_model + (1 - model_weight) * p_fair   (= p_fair without a model)
    ev       p_final * best_odds - 1 ;  edge_pct = 100 * ev
    stake    quarter-Kelly with the app's caps (football_hunter.core.value.suggested_stake) when
             ev >= min_edge, else 0

CLI:
    python -m tools.value_scanner data/fixtures.csv --model models/E0.json --div E0 --bankroll 1000
"""

from __future__ import annotations

import argparse
import math

import pandas as pd

from . import odds as O

MARKETS: dict[str, dict[str, dict[str, tuple[str, ...]]]] = {
    "1X2": {
        "home": {
            "sharp": ("PSH",),
            "avg": ("AvgH", "BbAvH"),
            "best": ("MaxH", "BbMxH"),
        },
        "draw": {
            "sharp": ("PSD",),
            "avg": ("AvgD", "BbAvD"),
            "best": ("MaxD", "BbMxD"),
        },
        "away": {
            "sharp": ("PSA",),
            "avg": ("AvgA", "BbAvA"),
            "best": ("MaxA", "BbMxA"),
        },
    },
    "OU2.5": {
        "over": {
            "sharp": ("P>2.5",),
            "avg": ("Avg>2.5", "BbAv>2.5"),
            "best": ("Max>2.5", "BbMx>2.5"),
        },
        "under": {
            "sharp": ("P<2.5",),
            "avg": ("Avg<2.5", "BbAv<2.5"),
            "best": ("Max<2.5", "BbMx<2.5"),
        },
    },
}
MODEL_KEYS = {"1X2": "1x2", "OU2.5": "ou2.5"}
COLUMNS = [
    "div",
    "date",
    "time",
    "match",
    "market",
    "selection",
    "sharp_odds",
    "best_odds",
    "price_source",
    "p_fair",
    "p_model",
    "p_final",
    "ev",
    "edge_pct",
    "kelly",
    "stake",
]


def _price(row: pd.Series, cols: tuple[str, ...]) -> float | None:
    for c in cols:
        v = row.get(c)
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f) and f > 1.0:
            return f
    return None


def _fair(
    row: pd.Series, market: str, method: str
) -> tuple[list[float] | None, str | None, list[float | None]]:
    sels = MARKETS[market]
    for source, kind in (("pinnacle", "sharp"), ("average", "avg")):
        prices = [_price(row, sels[s][kind]) for s in sels]
        if all(p is not None for p in prices):
            return (
                O.devig([float(p) for p in prices if p is not None], method),
                source,
                prices,
            )  # type: ignore[arg-type]
    return None, None, [None] * len(sels)


def scan(
    fixtures: pd.DataFrame,
    model=None,
    bankroll: float = 1000.0,
    min_edge: float = 0.02,
    model_weight: float = 0.5,
    method: str = "power",
) -> pd.DataFrame:
    """One row per fixture x market x selection with a fair price; see the module docstring."""
    rows = []
    for _, r in fixtures.iterrows():
        home, away = (
            str(r.get("HomeTeam", "") or "").strip(),
            str(r.get("AwayTeam", "") or "").strip(),
        )
        if not home or not away:
            continue
        model_probs = None
        if model is not None and model.knows(home) and model.knows(away):
            model_probs = model.probabilities(home, away)
        for market, sels in MARKETS.items():
            fair, source, sharp = _fair(r, market, method)
            if fair is None:
                continue
            for (sel, cols), p_fair, sharp_odds in zip(sels.items(), fair, sharp):
                best = _price(r, cols["best"]) or _price(r, cols["avg"]) or sharp_odds
                p_model = model_probs[MODEL_KEYS[market]][sel] if model_probs else None
                p_final = (
                    p_fair
                    if p_model is None
                    else model_weight * p_model + (1 - model_weight) * p_fair
                )
                ev = O.expected_value(p_final, best)
                stake = (
                    O.suggested_stake(p_final, best, bankroll)
                    if ev >= min_edge
                    else None
                )
                rows.append(
                    {
                        "div": r.get("Div"),
                        "date": r.get("Date"),
                        "time": r.get("Time"),
                        "match": f"{home} v {away}",
                        "market": market,
                        "selection": sel,
                        "sharp_odds": sharp_odds,
                        "best_odds": best,
                        "price_source": source,
                        "p_fair": round(p_fair, 4),
                        "p_model": None if p_model is None else round(p_model, 4),
                        "p_final": round(p_final, 4),
                        "ev": round(ev, 4),
                        "edge_pct": round(100 * ev, 2),
                        "kelly": round(stake.full_kelly, 4) if stake else 0.0,
                        "stake": stake.amount if stake else 0.0,
                    }
                )
    out = pd.DataFrame(rows, columns=COLUMNS)
    return (
        out.sort_values("ev", ascending=False, kind="stable").reset_index(drop=True)
        if len(out)
        else out
    )


def main(argv: list[str] | None = None) -> None:
    from .dixon_coles import DixonColes

    ap = argparse.ArgumentParser(
        description="Find value bets in a football-data.co.uk fixtures.csv"
    )
    ap.add_argument("fixtures")
    ap.add_argument("--model", help="models/<div>.json from tools.dixon_coles")
    ap.add_argument("--div", help="only this division, e.g. E0")
    ap.add_argument("--bankroll", type=float, default=1000.0)
    ap.add_argument("--min-edge", type=float, default=0.02)
    ap.add_argument("--all", action="store_true", help="show rows without a stake too")
    a = ap.parse_args(argv)
    fx = pd.read_csv(a.fixtures, encoding_errors="replace")
    if a.div and "Div" in fx.columns:
        fx = fx[fx["Div"] == a.div]
    model = DixonColes.load(a.model) if a.model else None
    out = scan(fx, model=model, bankroll=a.bankroll, min_edge=a.min_edge)
    if not a.all:
        out = out[out.stake > 0]
    with pd.option_context("display.max_rows", 200, "display.width", 200):
        print(out.to_string(index=False) if len(out) else "no value found")


if __name__ == "__main__":
    main()
