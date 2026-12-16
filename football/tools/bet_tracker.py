"""Bet log (CSV) with closing-line value, profit, ROI and a t-test on CLV.

The log is a plain CSV (default football/data/bets.csv) so it can be opened in a spreadsheet.
CLV uses the app's definition: odds_taken * p_close - 1, where p_close is the de-margined closing price.

CLI:
    python -m tools.bet_tracker add --match "Arsenal v Chelsea" --market 1X2 --selection home \
        --odds 2.25 --stake 20 --p-final 0.47 --strategy value
    python -m tools.bet_tracker close 1 --close-odds 2.10 3.50 3.60 --pick 0
    python -m tools.bet_tracker settle 1 win
    python -m tools.bet_tracker report
"""

from __future__ import annotations

import argparse
import csv
import math
import os
import statistics
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import odds as O

FIELDS = [
    "id",
    "placed_at",
    "match",
    "market",
    "selection",
    "odds",
    "stake",
    "p_final",
    "strategy",
    "close_odds",
    "close_pick",
    "p_close",
    "clv",
    "result",
    "profit",
    "settled_at",
]
RESULTS = {"win", "loss", "push", "void", "half_win", "half_loss"}
_FLOATS = {"odds", "stake", "p_final", "p_close", "clv", "profit"}


def default_log() -> Path:
    from football._paths import football_dir  # local import: works in both run modes

    return football_dir() / "data" / "bets.csv"


def _parse(row: dict) -> dict:
    out: dict = dict(row)
    out["id"] = int(row["id"])
    for k in _FLOATS:
        out[k] = float(row[k]) if row.get(k) not in (None, "") else None
    out["close_odds"] = (
        [float(x) for x in row["close_odds"].split()] if row.get("close_odds") else None
    )
    out["close_pick"] = (
        int(row["close_pick"]) if row.get("close_pick") not in (None, "") else None
    )
    return out


def _format(row: dict) -> dict:
    out = {k: row.get(k) for k in FIELDS}
    if isinstance(out["close_odds"], list):
        out["close_odds"] = " ".join(f"{x:g}" for x in out["close_odds"])
    return {k: "" if v is None else v for k, v in out.items()}


def read(path: str | Path | None = None) -> list[dict]:
    p = Path(path) if path else default_log()
    if not p.exists():
        return []
    with p.open(newline="", encoding="utf-8") as fh:
        return [_parse(r) for r in csv.DictReader(fh)]


def write(path: str | Path, rows: list[dict]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".bets-")
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(_format(r) for r in rows)
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _find(rows: list[dict], bet_id: int) -> dict:
    for r in rows:
        if r["id"] == bet_id:
            return r
    raise KeyError(f"no bet with id {bet_id}")


def add(
    path: str | Path,
    *,
    match: str,
    market: str,
    selection: str,
    odds: float,
    stake: float,
    p_final: float | None = None,
    strategy: str = "manual",
) -> int:
    if odds <= 1 or stake <= 0:
        raise ValueError("odds must be > 1 and stake > 0")
    if p_final is not None and not 0 < p_final < 1:
        raise ValueError("p_final must be in (0, 1)")
    rows = read(path)
    bet_id = max((r["id"] for r in rows), default=0) + 1
    rows.append(
        {
            "id": bet_id,
            "placed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "match": match,
            "market": market,
            "selection": selection,
            "odds": float(odds),
            "stake": float(stake),
            "p_final": p_final,
            "strategy": strategy or "manual",
        }
    )
    write(path, rows)
    return bet_id


def close(
    path: str | Path,
    bet_id: int,
    close_odds: list[float],
    pick: int,
    method: str = "power",
) -> float:
    """Record the closing market (all outcomes) and the CLV of the bet; returns the CLV."""
    rows = read(path)
    r = _find(rows, bet_id)
    if not 0 <= pick < len(close_odds):
        raise ValueError("pick must index into close_odds")
    p_close = O.devig(close_odds, method)[pick]
    r.update(
        close_odds=[float(x) for x in close_odds],
        close_pick=pick,
        p_close=round(p_close, 6),
        clv=round(O.clv_from_fair_probability(r["odds"], p_close), 6),
    )
    write(path, rows)
    return r["clv"]


def settle(path: str | Path, bet_id: int, result: str) -> float:
    result = result.lower().replace("-", "_")
    if result not in RESULTS:
        raise ValueError(f"result must be one of {sorted(RESULTS)}")
    rows = read(path)
    r = _find(rows, bet_id)
    win = r["stake"] * (r["odds"] - 1)
    profit = {
        "win": win,
        "loss": -r["stake"],
        "push": 0.0,
        "void": 0.0,
        "half_win": win / 2,
        "half_loss": -r["stake"] / 2,
    }[result]
    r.update(
        result=result,
        profit=round(profit, 2),
        settled_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    write(path, rows)
    return r["profit"]


def _t_stat(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    sd = statistics.stdev(values)
    return None if sd == 0 else statistics.fmean(values) / (sd / math.sqrt(len(values)))


def _summary(rows: list[dict]) -> dict:
    settled = [r for r in rows if r.get("result")]
    staked = sum(r["stake"] for r in settled if r["result"] != "void")
    profit = round(sum(r["profit"] or 0.0 for r in settled), 2)
    clvs = [r["clv"] for r in rows if r.get("clv") is not None]
    wins = sum(r["result"] in ("win", "half_win") for r in settled)
    return {
        "n": len(rows),
        "settled": len(settled),
        "open": len(rows) - len(settled),
        "staked": round(staked, 2),
        "profit": profit,
        "roi": round(profit / staked, 4) if staked else None,
        "win_rate": round(wins / len(settled), 4) if settled else None,
        "clv_n": len(clvs),
        "clv_mean": round(statistics.fmean(clvs), 4) if clvs else None,
        "clv_beat_rate": round(sum(c > 0 for c in clvs) / len(clvs), 4)
        if clvs
        else None,
        "clv_t": None if (t := _t_stat(clvs)) is None else round(t, 3),
    }


def report(rows: list[dict]) -> dict:
    """Totals plus a breakdown by strategy. CLV is the early, low-noise signal of skill; profit is noisy."""
    total = _summary(rows)
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r.get("strategy") or "manual", []).append(r)
    total = {"bets": total.pop("n"), **total}
    total["by_strategy"] = {k: _summary(v) for k, v in sorted(by.items())}
    return total


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Bet log with CLV and ROI")
    ap.add_argument("--log", help="CSV path (default football/data/bets.csv)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a_ = sub.add_parser("add")
    a_.add_argument("--match", required=True)
    a_.add_argument("--market", required=True)
    a_.add_argument("--selection", required=True)
    a_.add_argument("--odds", type=float, required=True)
    a_.add_argument("--stake", type=float, required=True)
    a_.add_argument("--p-final", type=float)
    a_.add_argument("--strategy", default="manual")
    c = sub.add_parser("close")
    c.add_argument("id", type=int)
    c.add_argument("--close-odds", type=float, nargs="+", required=True)
    c.add_argument("--pick", type=int, required=True)
    s = sub.add_parser("settle")
    s.add_argument("id", type=int)
    s.add_argument("result", choices=sorted(RESULTS))
    sub.add_parser("report")
    a = ap.parse_args(argv)
    log = Path(a.log) if a.log else default_log()
    if a.cmd == "add":
        print(
            "bet",
            add(
                log,
                match=a.match,
                market=a.market,
                selection=a.selection,
                odds=a.odds,
                stake=a.stake,
                p_final=a.p_final,
                strategy=a.strategy,
            ),
            "added",
        )
    elif a.cmd == "close":
        print(f"CLV {close(log, a.id, a.close_odds, a.pick):+.2%}")
    elif a.cmd == "settle":
        print(f"profit {settle(log, a.id, a.result):+.2f}")
    else:
        rep = report(read(log))
        for k, v in rep.items():
            if k != "by_strategy":
                print(f"{k:>14}: {v}")
        for name, sm in rep["by_strategy"].items():
            print(
                f"  [{name}] n={sm['n']} profit={sm['profit']} roi={sm['roi']} clv_mean={sm['clv_mean']}"
            )


if __name__ == "__main__":
    main()
