"""Pre-bet checklist: a 0-100 score that makes you stop and look before placing a bet.

Weights (sum 100):
    edge         35  expected value over the fair price (full marks at 6 %+, nothing under 2 %)
    agreement    20  model and market point the same way
    news         20  team news confirmed (line-ups out) / none / unknown / against
    market       15  price taken in a sharp, liquid market (sharp / mainstream / thin)
    stake        10  stake within the 2 % per-pick cap

CLI:
    python -m tools.match_checklist --edge 4 --agree yes --news confirmed --market sharp --stake-pct 1.5
"""

from __future__ import annotations

import argparse

NEWS = {"confirmed": 1.0, "none": 0.6, "unknown": 0.3, "against": 0.0}
MARKET = {"sharp": 1.0, "mainstream": 0.6, "thin": 0.2}
VERDICTS = ((75, "go"), (55, "small stake only"), (0, "skip"))


def score(
    edge_pct: float,
    agree: bool,
    news: str = "unknown",
    market: str = "mainstream",
    stake_pct: float | None = None,
) -> dict:
    if news not in NEWS or market not in MARKET:
        raise ValueError(
            f"news must be one of {list(NEWS)}, market one of {list(MARKET)}"
        )
    parts = {
        "edge": 35 * min(max((edge_pct - 2.0) / 4.0, 0.0), 1.0),
        "agreement": 20.0 if agree else 0.0,
        "news": 20 * NEWS[news],
        "market": 15 * MARKET[market],
        "stake": 10.0 if stake_pct is None or stake_pct <= 2.0 else 0.0,
    }
    total = round(sum(parts.values()))
    verdict = next(v for limit, v in VERDICTS if total >= limit)
    warnings = []
    if edge_pct < 2:
        warnings.append("edge under 2 %: the model error is larger than the edge")
    if news == "against":
        warnings.append("team news goes against the bet")
    if stake_pct is not None and stake_pct > 2:
        warnings.append("stake above the 2 % per-pick cap")
    return {
        "score": total,
        "verdict": verdict,
        "parts": {k: round(v, 1) for k, v in parts.items()},
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Score a bet before placing it (0-100)")
    ap.add_argument(
        "--edge", type=float, required=True, help="expected value in percent, e.g. 4"
    )
    ap.add_argument(
        "--agree", choices=["yes", "no"], required=True, help="model and market agree?"
    )
    ap.add_argument("--news", choices=list(NEWS), default="unknown")
    ap.add_argument("--market", choices=list(MARKET), default="mainstream")
    ap.add_argument("--stake-pct", type=float)
    a = ap.parse_args(argv)
    res = score(a.edge, a.agree == "yes", a.news, a.market, a.stake_pct)
    print(f"score {res['score']}/100 -> {res['verdict']}")
    for k, v in res["parts"].items():
        print(f"  {k:>9}: {v}")
    for w in res["warnings"]:
        print(f"  ! {w}")


if __name__ == "__main__":
    main()
