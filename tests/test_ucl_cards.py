from datetime import datetime, timezone

from football_hunter.ucl_cards import _build_combinations


def candidate(fixture_id, odds=2.7, probability=0.45, quality=80):
    return {
        "fixture_id": fixture_id,
        "match": f"Team {fixture_id} × Opponent {fixture_id}",
        "kickoff": datetime(2026, 11, 29, 19, 0, tzinfo=timezone.utc),
        "market": "أكثر من 1.5 هدف",
        "selection": "over",
        "odds": odds,
        "probability": probability,
        "conservative_probability": probability,
        "interval": (probability, min(1.0, probability + 0.1)),
        "conservative_ev": probability * odds - 1,
        "quality": quality,
        "reliability": 80,
        "sample": 20,
        "reasons": [],
        "risks": [],
        "odds_age": 1.0,
        "fixture_age": 1.0,
    }


def test_ucl_card_must_reach_50_and_have_four_distinct_fixtures():
    cards = _build_combinations([candidate(i) for i in range(1, 5)])
    assert cards
    assert cards[0]["odds"] >= 50.0
    assert len(cards[0]["legs"]) >= 4
    ids = [leg["fixture_id"] for leg in cards[0]["legs"]]
    assert len(ids) == len(set(ids))


def test_ucl_does_not_pad_short_card_to_reach_50():
    cards = _build_combinations([candidate(i, odds=2.0) for i in range(1, 4)])
    assert cards == []


def test_ucl_search_can_return_multiple_distinct_alternatives():
    cards = _build_combinations([candidate(i) for i in range(1, 9)])
    assert len(cards) >= 2
    for card in cards:
        assert card["odds"] >= 50.0
        ids = [leg["fixture_id"] for leg in card["legs"]]
        assert len(ids) == len(set(ids))
