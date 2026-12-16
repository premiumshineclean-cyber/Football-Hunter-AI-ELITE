"""Analyse a user's historical bets (descriptive only; no guarantee of future results)."""
from collections import defaultdict


def _summ(rows):
    n = len(rows)
    settled = [r for r in rows if r["result"] in ("won", "lost")]
    won = sum(r["result"] == "won" for r in settled)
    stake = sum(r["stake"] or 0 for r in settled)
    ret = sum((r["stake"] or 0) * (r["odds"] or 0) for r in settled if r["result"] == "won")
    return {"bets": n, "settled": len(settled), "win_rate": won / len(settled) if settled else None,
            "profit": ret - stake if stake else None, "roi": (ret - stake) / stake if stake else None}


def group_performance(bets: list[dict], key) -> dict:
    groups = defaultdict(list)
    for b in bets:
        groups[key(b) or "unknown"].append(b)
    return {k: _summ(v) for k, v in groups.items()}


def odds_band(b: dict) -> str | None:
    o = b.get("odds")
    if not o:
        return None
    for hi, name in ((1.5, "<1.5"), (2.0, "1.5-2.0"), (3.0, "2.0-3.0"), (5.0, "3.0-5.0")):
        if o < hi:
            return name
    return "5.0+"


def analyse(bets: list[dict]) -> dict:
    return {
        "overall": _summ(bets),
        "by_league": group_performance(bets, lambda b: b.get("league")),
        "by_market": group_performance(bets, lambda b: b.get("market")),
        "by_odds_band": group_performance(bets, odds_band),
        "singles_vs_acca": group_performance(bets, lambda b: "acca" if b.get("is_accumulator") else "single"),
    }
