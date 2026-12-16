"""Walk-forward evaluation of the bot's models against the betting market on real results.

Downloads football-data.co.uk season files (free) and answers three questions honestly:

1. Accuracy (1X2 log loss / Brier) of: league base rates, the previous goals-only scoring
   model, the current one (time-weighted, shots on target), internal Elo, and the closing
   market average. Every prediction only uses matches played before it; Elo settings are
   tuned on the first season only.
2. Do the models add information when pooled with the market (early and closing prices)?
3. When the models disagree with the early price, does the closing price move their way,
   and what did betting those disagreements return?
4. Over/under 2.5 accuracy, and what the automatic calibration changes (fitted on the
   older half of the test period, scored on the newer half).
5. The value decision itself: does a price look good because it beats the market's fair
   line, or because our fused estimate disagrees with the market? Replays both selection
   rules on the same matches and reports hit rate, calibration and flat-stake ROI with a
   confidence interval. This is what settles how ``fusion.evaluate`` computes EV.

Usage:  python scripts/evaluate_models.py [--leagues E0,SP1,...] [--split 2025-07-01]
"""
from __future__ import annotations

import argparse
import asyncio
import math
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from football_hunter.analytics import calibration as C  # noqa: E402
from football_hunter.analytics import models as M  # noqa: E402
from football_hunter.analytics.elo import EloParams, EloState, Match, fit_outcome_model, outcome  # noqa: E402
from football_hunter.analytics.market import shin_probabilities  # noqa: E402
from football_hunter.data.football_data_uk import (DEFAULT_LEAGUES, DIVISIONS, FootballDataUK,  # noqa: E402
                                                   parse_kickoff, row_teams, season_code)

IDX = {"home": 0, "draw": 1, "away": 2}


def _i(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _f(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 1 else None


async def load(leagues: str, seasons: list[str]) -> list[tuple]:
    provider = FootballDataUK(leagues)
    provider.limiter = None
    out = []
    for division in provider.leagues:
        if division not in DIVISIONS:
            continue
        for code in seasons:
            try:
                rows = await provider.season_rows(division, code)
            except Exception as exc:  # noqa: BLE001 - a missing season is reported and skipped
                print(f"skip {division} {code}: {exc}")
                continue
            for r in rows:
                home, away = row_teams(r)
                try:
                    kickoff = parse_kickoff(r.get("Date", ""), r.get("Time"))
                    hg, ag = int(r["FTHG"]), int(r["FTAG"])
                except (KeyError, TypeError, ValueError):
                    continue
                early = [_f(r.get(c)) for c in ("AvgH", "AvgD", "AvgA")]
                best = [_f(r.get(c)) for c in ("MaxH", "MaxD", "MaxA")]
                closing = [_f(r.get(c)) for c in ("AvgCH", "AvgCD", "AvgCA")]
                ou_closing = [_f(r.get(c)) for c in ("AvgC>2.5", "AvgC<2.5")]
                out.append((kickoff, DIVISIONS[division][0], home, away, hg, ag, early, closing,
                            _i(r.get("HST")), _i(r.get("AST")), ou_closing, best))
    return sorted(out, key=lambda x: x[0])


def log_loss(p, y):
    return -math.log(max(p[IDX[y]], 1e-9))


def brier(p, y):
    return sum((p[k] - (1.0 if IDX[y] == k else 0.0)) ** 2 for k in range(3))


def pool(ps, ws):
    raw = [math.exp(sum(w * math.log(max(p[k], 1e-9)) for p, w in zip(ps, ws))) for k in range(3)]
    total = sum(raw)
    return [x / total for x in raw]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--leagues", default=DEFAULT_LEAGUES)
    parser.add_argument("--split", default=None, help="test period start (default: start of the previous season)")
    args = parser.parse_args()
    now = datetime.now(timezone.utc).date()
    current = season_code(now)
    start_year = int("20" + current[:2])
    seasons = [f"{(start_year - k) % 100:02d}{(start_year - k + 1) % 100:02d}" for k in (3, 2, 1, 0)]
    split = (datetime.fromisoformat(args.split).replace(tzinfo=timezone.utc) if args.split
             else datetime(start_year - 1, 7, 1, tzinfo=timezone.utc))
    data = asyncio.run(load(args.leagues, seasons))
    print(f"matches: {len(data)} · seasons {seasons} · test period from {split.date()}")
    first = data[0][0]
    warm = first.replace(month=10, day=15) if first.month < 10 else first

    def run(params):
        state = EloState(params)
        rows = []
        for ko, lg, h, a, hg, ag, *_ in data:
            seasoned = state.known(h) and state.known(a)
            rows.append((state.update(Match(ko, lg, h, a, hg, ag)), seasoned))
        return rows

    best = None
    for k in (15, 20, 25, 30, 35):
        for hfa in (40, 55, 70, 85):
            rows = run(EloParams(k=k, home_advantage=hfa))
            train = [(d, outcome(x[4], x[5])) for (d, ok), x in zip(rows, data) if ok and warm <= x[0] < split]
            half = len(train) // 2
            model = fit_outcome_model([d for d, _ in train[:half]], [y for _, y in train[:half]])
            score = np.mean([log_loss(model.probabilities(d), y) for d, y in train[half:]])
            if best is None or score < best[0]:
                best = (score, k, hfa)
    print(f"Elo tuned on the training period only: K={best[1]}, home advantage={best[2]}")
    rows = run(EloParams(k=best[1], home_advantage=best[2]))
    train = [(d, outcome(x[4], x[5])) for (d, ok), x in zip(rows, data) if ok and warm <= x[0] < split]
    model = fit_outcome_model([d for d, _ in train], [y for _, y in train])

    base = defaultdict(lambda: [1, 1, 1])
    history = defaultdict(list)
    fits: dict = {}
    recs = []
    for (d, ok), (ko, lg, h, a, hg, ag, early, closing, hst, ast, ou_closing, best) in zip(rows, data):
        y = outcome(hg, ag)
        key = (lg, ko.date())
        if key not in fits:
            fits.pop(next((k for k in fits if k[0] == lg), None), None)
            fits[key] = None
            if len(history[lg]) >= 200:
                try:
                    old = [(x.home, x.away, x.hg, x.ag) for x in history[lg]]
                    fits[key] = (M.fit_ratings(old, shrink=4.0, decay=0, goals_weight=1.0),
                                 M.fit_ratings(history[lg], now=ko))
                except M.InsufficientData:
                    pass
        poisson = current = None
        if fits[key]:
            try:
                p = M.predict_match(fits[key][0], h, a)["markets"]
                poisson = (p["1X2"]["home"], p["1X2"]["draw"], p["1X2"]["away"])
                current = M.predict_match(fits[key][1], h, a)["markets"]
            except M.InsufficientData:
                poisson = current = None
        if ko >= split and ok and poisson and current and all(early) and all(closing):
            counts = base[lg]
            recs.append({"y": y, "hg": hg, "ag": ag, "kickoff": ko, "base": [c / sum(counts) for c in counts],
                         "poisson": poisson, "current": tuple(current["1X2"][k] for k in ("home", "draw", "away")),
                         "markets": current, "elo": model.probabilities(d), "early": shin_probabilities(early)[0],
                         "closing": shin_probabilities(closing)[0], "early_prices": early,
                         "best_prices": best if best and all(best) else early,
                         "ou_closing": shin_probabilities(ou_closing)[0][0] if all(ou_closing) else None,
                         "ou_old": p["OU2.5"]["over"]})
        base[lg][IDX[y]] += 1
        history[lg].append(M.Result(h, a, hg, ag, ko, hst, ast))

    print(f"\n1) accuracy on {len(recs)} test matches (lower is better)")
    for name in ("base", "poisson", "current", "elo", "early", "closing"):
        print(f"   {name:8s} log loss {np.mean([log_loss(r[name], r['y']) for r in recs]):.4f}"
              f" · brier {np.mean([brier(r[name], r['y']) for r in recs]):.4f}")
    print("\n2) pooling the models (Elo 0.6 / current scoring model 0.4) with the market")
    for ref in ("early", "closing"):
        for wm in (1.0, 0.9, 0.8, 0.7):
            score = np.mean([log_loss(pool([r[ref], r["elo"], r["current"]], [wm, 0.6 * (1 - wm), 0.4 * (1 - wm)]),
                                      r["y"]) for r in recs])
            print(f"   {ref:7s} market {wm:.1f} + models {1 - wm:.1f}: {score:.4f}")
    print("\n3) when the models are above the early market price")
    for threshold in (0.03, 0.05, 0.08):
        moves, profits = [], []
        for r in recs:
            m = pool([r["elo"], r["current"]], [0.6, 0.4])
            for k, sel in enumerate(("home", "draw", "away")):
                if m[k] - r["early"][k] >= threshold:
                    moves.append(r["closing"][k] - r["early"][k])
                    profits.append(r["early_prices"][k] - 1 if r["y"] == sel else -1.0)
        if moves:
            print(f"   ≥{threshold:.0%}: n={len(moves)} · closing moved toward models in {np.mean([m > 0 for m in moves]):.0%}"
                  f" · average move {np.mean(moves):+.2%} · flat ROI at the early average price {np.mean(profits):+.1%}")

    print("\n4) over/under 2.5 and automatic calibration (fitted on the older half, scored on the newer)")
    half = len(recs) // 2
    calibrator = C.fit_calibrator(recs[:half])
    newer = [r for r in recs[half:] if r["ou_closing"] is not None]
    for name, fn in (("previous model", lambda r: r["ou_old"]),
                     ("current model", lambda r: r["markets"]["OU2.5"]["over"]),
                     ("current + calibration", lambda r: calibrator.apply(r["markets"])["OU2.5"]["over"]),
                     ("closing market", lambda r: r["ou_closing"])):
        print(f"   {name:22s} log loss {np.mean([C.log_loss_binary(fn(r), r['hg'] + r['ag'] > 2.5) for r in newer]):.4f}")
    print("\n5) the value decision, using only what is known when the bet is placed:")
    print("   fair line = de-vigged early consensus · price = best early price across books")
    logit = lambda p: math.log(min(max(p, 1e-6), 1 - 1e-6) / (1 - min(max(p, 1e-6), 1 - 1e-6)))  # noqa: E731
    expit = lambda z: 1 / (1 + math.exp(-z))  # noqa: E731
    for rule in ("fused estimate", "market fair line"):
        for threshold in (0.02, 0.05):
            profits, claimed, hits = [], [], 0
            for r in recs:
                for k, sel in enumerate(("home", "draw", "away")):
                    market_p = r["early"][k]
                    if rule == "fused estimate":
                        weights = ((0.85, market_p), (0.05, r["current"][k]), (0.07, r["elo"][k]))
                        total = sum(w for w, _ in weights)
                        probability = expit(sum(w * logit(p) for w, p in weights) / total)
                    else:
                        probability = market_p
                    price = r["best_prices"][k]
                    if probability * price - 1 < threshold or probability > 0.9:
                        continue
                    won = r["y"] == sel
                    profits.append(price - 1 if won else -1.0)
                    claimed.append(probability)
                    hits += won
            if len(profits) < 40:
                continue
            roi = float(np.mean(profits))
            se = float(np.std(profits, ddof=1)) / math.sqrt(len(profits))
            print(f"   {rule:<18} EV>={threshold:.0%}: n={len(profits):5d}"
                  f" claimed {np.mean(claimed):.1%} actual {hits / len(profits):.1%}"
                  f" ROI {roi:+.2%} [{roi - 1.96 * se:+.1%}, {roi + 1.96 * se:+.1%}]")

    raw = np.mean([log_loss(r["current"], r["y"]) for r in recs[half:]])
    cal = np.mean([log_loss([calibrator.apply(r["markets"])["1X2"][k] for k in ("home", "draw", "away")], r["y"])
                   for r in recs[half:]])
    print(f"   1X2 current {raw:.4f} -> calibrated {cal:.4f} on {len(recs) - half} matches")


if __name__ == "__main__":
    main()
