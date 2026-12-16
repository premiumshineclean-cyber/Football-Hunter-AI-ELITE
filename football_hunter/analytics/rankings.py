"""Transparent ranking helpers for probability and bookmaker value lists."""
from __future__ import annotations

from collections.abc import Iterable


def highest_probability(
    scans: list[dict],
    limit: int = 10,
    min_reliability: float = 55.0,
    min_sample: int = 16,
    min_probability: float = 0.55,
    max_probability: float = 0.90,
) -> list[dict]:
    """Rank one market per fixture by conservative probability, never by raw score alone.

    Near-certain selections (above ``max_probability``, fair odds ~1.11 or shorter) are
    skipped: they would always top the list while carrying no practical information.
    """
    best_by_fixture: dict[int, dict] = {}
    for item in scans:
        analysis = item.get("analysis") or {}
        fixture = item.get("fixture")
        if fixture is None or "markets" not in analysis:
            continue
        reliability = float(analysis.get("reliability", 0))
        if reliability < min_reliability:
            continue
        for key, market in analysis["markets"].items():
            probability = float(market.get("probability", 0))
            interval = market.get("interval") or (0.0, probability)
            lower = float(interval[0])
            sample = int(market.get("sample", 0))
            if (sample < min_sample or probability < min_probability or lower <= 0
                    or probability > max_probability):
                continue
            row = {
                "fixture": fixture,
                "analysis": analysis,
                "key": key,
                "market": market,
                "conservative_probability": lower,
            }
            fixture_id = getattr(fixture, "id", id(fixture))
            previous = best_by_fixture.get(fixture_id)
            rank = (lower, probability, reliability, sample)
            if previous is None or rank > previous["_rank"]:
                row["_rank"] = rank
                best_by_fixture[fixture_id] = row
    ranked = sorted(
        best_by_fixture.values(),
        key=lambda row: row["_rank"],
        reverse=True,
    )[: max(0, limit)]
    for row in ranked:
        row.pop("_rank", None)
    return ranked


def best_value(
    candidates: Iterable,
    limit: int = 10,
    max_age_hours: float = 24.0,
    min_conservative_ev: float = 0.03,
    min_market_edge: float = 0.02,
) -> list:
    """Return fresh, actually-priced candidates with conservative positive EV."""
    best_by_fixture = {}
    for candidate in candidates:
        age = getattr(candidate, "data_age_hours", None)
        odds = getattr(candidate, "odds", None)
        probability = getattr(candidate, "prob", None)
        if age is None or float(age) < 0 or float(age) > max_age_hours:
            continue
        if odds is None or float(odds) <= 1.0 or probability is None or not 0 < float(probability) < 1:
            continue
        conservative_ev = getattr(candidate, "conservative_ev", None)
        if conservative_ev is None or float(conservative_ev) < min_conservative_ev:
            continue
        market_edge = getattr(candidate, "market_edge", None)
        if market_edge is not None and float(market_edge) < min_market_edge:
            continue
        fixture_id = getattr(candidate, "fixture_id", None)
        if fixture_id is None:
            continue
        previous = best_by_fixture.get(fixture_id)
        if previous is None or candidate.conservative_ev > previous.conservative_ev:
            best_by_fixture[fixture_id] = candidate
    return sorted(
        best_by_fixture.values(),
        key=lambda candidate: (
            candidate.conservative_ev,
            candidate.market_edge if candidate.market_edge is not None else -1.0,
            candidate.prob,
        ),
        reverse=True,
    )[: max(0, limit)]
