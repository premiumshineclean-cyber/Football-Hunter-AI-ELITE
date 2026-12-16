"""Bet log with closing line value (CLV), ROI and a significance check.

The log is a CSV with the schema from the betting guide:
bet_id,date,league,match,market,selection,strategy,odds_taken,bookmaker,p_fair,p_model,p_final,
edge_pct,score_100,stake_pct,stake,odds_close_novig,clv_pct,result,profit

    python -m tools.bet_tracker add --match "Arsenal v Chelsea" --market 1X2 --selection home \
        --odds 2.25 --stake 20 --p-final 0.47 --strategy value
    python -m tools.bet_tracker close 1 --close-odds 2.10 3.50 3.60 --pick 0
    python -m tools.bet_tracker settle 1 win          # win | loss | push | half_win | half_loss
    python -m tools.bet_tracker report

CLV is the main health metric: results are noisy for hundreds of bets, CLV is not.
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    from . import odds as O
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tools import odds as O

FIELDS = [
    "bet_id",
    "date",
    "league",
    "match",
    "market",
    "selection",
    "strategy",
    "odds_taken",
    "bookmaker",
    "p_fair",
    "p_model",
    "p_final",
    "edge_pct",
    "score_100",
    "stake_pct",
    "stake",
    "odds_close_novig",
    "clv_pct",
    "result",
    "profit",
]
ROOT = Path(__file__).resolve().parent.parent  # the football/ folder
DEFAULT_LOG = ROOT / "data" / "bets.csv"
RESULT_MULT = {
    "win": 1.0,
    "half_win": 0.5,
    "push": 0.0,
    "half_loss": -0.5,
    "loss": -1.0,
}


def read(log: Path) -> list[dict]:
    if not log.exists():
        return []
    with log.open(newline="") as f:
        return list(csv.DictReader(f))


def write(log: Path, rows: list[dict]) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


def add(log: Path, **kw) -> dict:
    rows = read(log)
    nid = max((int(r["bet_id"]) for r in rows), default=0) + 1
    odds = float(kw["odds"])
    p = kw.get("p_final")
    row = {k: "" for k in FIELDS}
    row.update(
        {
            "bet_id": nid,
            "date": kw.get("date") or datetime.now(timezone.utc).date().isoformat(),
            "league": kw.get("league", ""),
            "match": kw["match"],
            "market": kw["market"],
            "selection": kw["selection"],
            "strategy": kw.get("strategy", ""),
            "odds_taken": odds,
            "bookmaker": kw.get("bookmaker", ""),
            "p_fair": kw.get("p_fair", ""),
            "p_model": kw.get("p_model", ""),
            "p_final": p if p is not None else "",
            "edge_pct": round(100 * O.ev(odds, float(p)), 2) if p is not None else "",
            "score_100": kw.get("score", ""),
            "stake": float(kw["stake"]),
            "stake_pct": round(100 * float(kw["stake"]) / float(kw["bankroll"]), 3)
            if kw.get("bankroll")
            else "",
        }
    )
    rows.append(row)
    write(log, rows)
    return row


def _find(rows: list[dict], bet_id: int) -> dict:
    for r in rows:
        if int(r["bet_id"]) == bet_id:
            return r
    raise SystemExit(f"bet {bet_id} not found")


def close(
    log: Path, bet_id: int, close_odds: list[float], pick: int, method: str = "shin"
) -> dict:
    """Record the closing price: give every outcome's closing odds at a sharp book, and which one you bet."""
    rows = read(log)
    r = _find(rows, bet_id)
    fair = O.devig(close_odds, method)[pick]
    r["odds_close_novig"] = round(1 / fair, 4)
    r["clv_pct"] = round(100 * O.clv(float(r["odds_taken"]), fair), 2)
    write(log, rows)
    return r


def settle(log: Path, bet_id: int, result: str) -> dict:
    if result not in RESULT_MULT:
        raise SystemExit(f"result must be one of {sorted(RESULT_MULT)}")
    rows = read(log)
    r = _find(rows, bet_id)
    m = RESULT_MULT[result]
    s, o = float(r["stake"]), float(r["odds_taken"])
    r["result"] = result
    r["profit"] = round(s * m * (o - 1) if m > 0 else s * m, 2)
    write(log, rows)
    return r


def report(rows: list[dict]) -> dict:
    settled = [r for r in rows if r["result"]]
    clvs = [float(r["clv_pct"]) for r in rows if r["clv_pct"] not in ("", None)]
    staked = sum(float(r["stake"]) for r in settled)
    profit = sum(float(r["profit"]) for r in settled)
    out = {
        "bets": len(rows),
        "settled": len(settled),
        "staked": round(staked, 2),
        "profit": round(profit, 2),
        "roi_pct": round(100 * profit / staked, 2) if staked else None,
        "clv_n": len(clvs),
        "clv_avg_pct": round(sum(clvs) / len(clvs), 2) if clvs else None,
        "clv_beat_rate": round(sum(c > 0 for c in clvs) / len(clvs), 3)
        if clvs
        else None,
    }
    # t-statistic of per-bet return; |t| > 2 is the first sign the result is not luck
    rets = [
        float(r["profit"]) / float(r["stake"]) for r in settled if float(r["stake"]) > 0
    ]
    if len(rets) > 1:
        mu = sum(rets) / len(rets)
        sd = math.sqrt(sum((x - mu) ** 2 for x in rets) / (len(rets) - 1))
        out["t_stat"] = round(mu / (sd / math.sqrt(len(rets))), 2) if sd > 0 else None
    by = {}
    for r in settled:
        k = r["strategy"] or "-"
        b = by.setdefault(k, {"n": 0, "staked": 0.0, "profit": 0.0})
        b["n"] += 1
        b["staked"] += float(r["stake"])
        b["profit"] += float(r["profit"])
    out["by_strategy"] = {
        k: {
            **v,
            "roi_pct": round(100 * v["profit"] / v["staked"], 2)
            if v["staked"]
            else None,
        }
        for k, v in by.items()
    }
    if out["settled"] < 300:
        out["note"] = (
            "Fewer than 300 settled bets: judge the method by CLV, not by ROI."
        )
    return out


def _cli() -> None:
    ap = argparse.ArgumentParser(
        prog="bet_tracker",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--log", type=Path, default=DEFAULT_LOG)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    for f in ("match", "market", "selection"):
        a.add_argument(f"--{f}", required=True)
    a.add_argument("--odds", type=float, required=True)
    a.add_argument("--stake", type=float, required=True)
    for f in ("league", "strategy", "bookmaker", "date"):
        a.add_argument(f"--{f}", default="")
    for f in ("p-final", "p-fair", "p-model", "bankroll", "score"):
        a.add_argument(f"--{f}", type=float)
    c = sub.add_parser("close")
    c.add_argument("bet_id", type=int)
    c.add_argument("--close-odds", type=float, nargs="+", required=True)
    c.add_argument(
        "--pick",
        type=int,
        required=True,
        help="index of your selection in --close-odds",
    )
    s = sub.add_parser("settle")
    s.add_argument("bet_id", type=int)
    s.add_argument("result")
    sub.add_parser("report")
    x = ap.parse_args()
    if x.cmd == "add":
        r = add(
            x.log,
            match=x.match,
            market=x.market,
            selection=x.selection,
            odds=x.odds,
            stake=x.stake,
            league=x.league,
            strategy=x.strategy,
            bookmaker=x.bookmaker,
            date=x.date,
            p_final=x.p_final,
            p_fair=x.p_fair,
            p_model=x.p_model,
            bankroll=x.bankroll,
            score=x.score,
        )
        print(f"added bet {r['bet_id']}")
    elif x.cmd == "close":
        r = close(x.log, x.bet_id, x.close_odds, x.pick)
        print(f"bet {r['bet_id']}: CLV {r['clv_pct']}%")
    elif x.cmd == "settle":
        r = settle(x.log, x.bet_id, x.result)
        print(f"bet {r['bet_id']}: {r['result']} {r['profit']}")
    else:
        import json

        print(json.dumps(report(read(x.log)), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    _cli()
