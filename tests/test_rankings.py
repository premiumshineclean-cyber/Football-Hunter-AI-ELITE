from types import SimpleNamespace

from football_hunter.analytics.rankings import best_value, highest_probability
from football_hunter.analytics.tickets import Candidate


def _scan(fixture_id, probability, lower, reliability=80, sample=30, label="فوز"):
    fixture = SimpleNamespace(id=fixture_id)
    market = {
        "probability": probability,
        "interval": (lower, min(1.0, probability + 0.1)),
        "sample": sample,
        "label": label,
        "confidence": "قوي",
    }
    return {
        "fixture": fixture,
        "analysis": {"markets": {"market": market}, "reliability": reliability},
    }


def test_highest_probability_uses_conservative_bound_and_deduplicates_fixtures():
    scans = [
        _scan(1, 0.91, 0.61, label="اختيار أ"),
        _scan(1, 0.86, 0.70, label="اختيار ب"),
        _scan(2, 0.88, 0.68),
        _scan(3, 0.99, 0.90, reliability=40),
        _scan(4, 0.98, 0.90, sample=10),
        _scan(5, 0.54, 0.50),
    ]
    ranked = highest_probability(scans, limit=10)
    assert [row["fixture"].id for row in ranked] == [1, 2]
    assert ranked[0]["market"]["label"] == "اختيار ب"
    assert ranked[0]["conservative_probability"] == 0.70


def test_highest_probability_respects_limit_and_ignores_insufficient_analysis():
    scans = [_scan(i, 0.8, 0.65) for i in range(1, 5)]
    scans.append({"fixture": SimpleNamespace(id=8), "analysis": {"insufficient": "no history"}})
    assert len(highest_probability(scans, limit=2)) == 2


def test_best_value_requires_real_fresh_price_and_conservative_ev():
    candidates = [
        Candidate(1, "A - B", "L", "1X2", "home", 2.0, 0.65, 1, 0.02, odds_source="book", market_prob=0.60),
        Candidate(2, "C - D", "L", "1X2", "away", 2.0, 0.65, 40, 0.02, odds_source="book", market_prob=0.60),
        Candidate(3, "E - F", "L", "1X2", "home", 1.4, 0.65, 1, 0.02, odds_source="book", market_prob=0.60),
        Candidate(4, "G - H", "L", "1X2", "draw", 2.0, 0.65, 1, 0.02, odds_source="book", market_prob=0.65),
    ]
    ranked = best_value(candidates, limit=10, max_age_hours=24)
    assert [candidate.fixture_id for candidate in ranked] == [1]


def test_best_value_keeps_best_selection_per_fixture_and_caps_results():
    candidates = [
        Candidate(1, "A - B", "L", "1X2", "home", 2.0, 0.66, 1, 0.01, market_prob=0.60),
        Candidate(1, "A - B", "L", "OU2.5", "over", 2.2, 0.70, 1, 0.01, market_prob=0.60),
        Candidate(2, "C - D", "L", "1X2", "away", 2.0, 0.66, 1, 0.01, market_prob=0.60),
    ]
    ranked = best_value(candidates, limit=1, max_age_hours=24)
    assert len(ranked) == 1
    assert ranked[0].fixture_id == 1
    assert ranked[0].selection == "over"
