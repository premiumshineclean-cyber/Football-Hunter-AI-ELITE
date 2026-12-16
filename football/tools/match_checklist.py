"""Pre-bet checklist with a 100-point score. A bet needs a price edge first; the score only
decides whether the rest of the evidence supports it.

    python -m tools.match_checklist --edge 4.5 --agree yes --news confirmed --market sharp \
        --sample good --clv-timing early --bankroll-ok yes

Thresholds: >= 70 bet (normal stake) | 55-69 small stake or wait for news | < 55 no bet.
"""

from __future__ import annotations

import argparse

WEIGHTS = {
    "edge": 30,  # size of EV at the best price vs the fair (no-vig) probability
    "agree": 15,  # model and sharp market point the same way
    "news": 15,  # line-ups / injuries confirmed from public sources
    "market": 10,  # liquid market with a sharp reference price (Pinnacle, exchange)
    "sample": 10,  # model fitted on enough recent data (xG-based preferred)
    "clv_timing": 10,  # betting before the expected move, not after it
    "bankroll": 10,  # stake within plan, no chasing, under exposure limits
}


def score(
    edge_pct: float,
    agree: str,
    news: str,
    market: str,
    sample: str,
    clv_timing: str,
    bankroll_ok: str,
) -> tuple[int, dict]:
    parts = {
        "edge": 0
        if edge_pct < 2
        else 15
        if edge_pct < 3
        else 22
        if edge_pct < 5
        else 30,
        "agree": {"yes": 15, "partly": 8, "no": 0}[agree],
        "news": {"confirmed": 15, "expected": 8, "unknown": 0, "against": -15}[news],
        "market": {"sharp": 10, "medium": 5, "thin": 0}[market],
        "sample": {"good": 10, "ok": 5, "poor": 0}[sample],
        "clv_timing": {"early": 10, "neutral": 5, "late": 0}[clv_timing],
        "bankroll": {"yes": 10, "no": -20}[bankroll_ok],
    }
    total = max(0, min(100, sum(parts.values())))
    if edge_pct > 15:  # huge "edge" is almost always a model or data error
        parts["warning"] = "edge above 15%: check team news and data before betting"
    return total, parts


def verdict(total: int) -> str:
    return "BET" if total >= 70 else "SMALL / WAIT" if total >= 55 else "NO BET"


def _cli() -> None:
    ap = argparse.ArgumentParser(
        prog="match_checklist",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--edge", type=float, required=True, help="EV %% at the best price")
    ap.add_argument("--agree", choices=["yes", "partly", "no"], default="partly")
    ap.add_argument(
        "--news",
        choices=["confirmed", "expected", "unknown", "against"],
        default="unknown",
    )
    ap.add_argument("--market", choices=["sharp", "medium", "thin"], default="medium")
    ap.add_argument("--sample", choices=["good", "ok", "poor"], default="ok")
    ap.add_argument(
        "--clv-timing", choices=["early", "neutral", "late"], default="neutral"
    )
    ap.add_argument("--bankroll-ok", choices=["yes", "no"], default="yes")
    a = ap.parse_args()
    t, parts = score(
        a.edge, a.agree, a.news, a.market, a.sample, a.clv_timing, a.bankroll_ok
    )
    for k, v in parts.items():
        print(f"{k:>11}: {v}")
    print(f"score {t}/100 -> {verdict(t)}")


if __name__ == "__main__":
    _cli()
