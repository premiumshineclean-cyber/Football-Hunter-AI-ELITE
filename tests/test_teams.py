from datetime import datetime, timedelta, timezone

import pytest

from football_hunter.data.teams import (ALIAS_GROUPS, ALIASES, canonical_key, match_all, match_pair,
                                        normalize_name, same_team, team_similarity)

KO = datetime(2026, 12, 5, 15, tzinfo=timezone.utc)


@pytest.mark.parametrize(("a", "b"), [
    ("Manchester United FC", "Man United"),
    ("Manchester United FC", "Man Utd"),
    ("Nott'm Forest", "Nottingham Forest FC"),
    ("Ath Madrid", "Club Atlético de Madrid"),
    ("FC Koln", "1. FC Köln"),
    ("Brighton", "Brighton & Hove Albion FC"),
    ("Wolves", "Wolverhampton Wanderers FC"),
    ("Paris SG", "Paris Saint-Germain FC"),
    ("M'gladbach", "Borussia Mönchengladbach"),
    ("Bodø/Glimt", "Bodo/Glimt"),
    ("Sp Lisbon", "Sporting Clube de Portugal"),
])
def test_known_spellings_share_one_identity(a, b):
    assert same_team(a, b)
    assert team_similarity(a, b) == 1.0


@pytest.mark.parametrize(("a", "b"), [
    ("Manchester City FC", "Manchester United FC"),
    ("Paris FC", "Paris Saint-Germain FC"),
    ("Real Sociedad B", "Real Sociedad"),
    ("Arsenal Women", "Arsenal FC"),
    ("Inter Miami", "FC Internazionale Milano"),
])
def test_different_clubs_or_squads_are_never_merged(a, b):
    assert not same_team(a, b)
    assert team_similarity(a, b) < 0.78


def test_alias_table_has_no_conflicting_spellings():
    for canonical, variants in ALIAS_GROUPS.items():
        for variant in (canonical, *variants):
            assert ALIASES[normalize_name(variant)] == canonical, variant


def test_unknown_names_keep_their_own_normalized_identity():
    assert canonical_key("Club Atlético Unknownia") == "atletico unknownia"
    assert canonical_key("Al Hilal Saudi FC") == "al hilal saudi"
    assert team_similarity("Al Hilal", "Al Hilal Saudi FC") >= 0.78


def test_pair_matching_requires_both_teams_and_time():
    candidates = [("Manchester United FC", "Chelsea FC", KO, "a"),
                  ("Manchester City FC", "Chelsea FC", KO + timedelta(days=3), "b")]
    assert match_pair("Man United", "Chelsea", KO + timedelta(hours=1), candidates) == "a"
    assert match_pair("Man United", "Chelsea", KO + timedelta(days=2), candidates) is None
    assert match_pair("Man United", "Arsenal", KO, candidates) is None


def test_pair_matching_returns_cross_source_duplicates_and_refuses_ambiguity():
    duplicates = [("Arsenal FC", "Chelsea FC", KO, 1), ("Arsenal", "Chelsea", KO, 2)]
    assert match_all("Arsenal", "Chelsea", KO, duplicates) == [1, 2]
    ambiguous = [("Al Ahli Jeddah", "Al Ittihad", KO, 1), ("Al Ahli Doha", "Al Ittihad", KO, 2)]
    assert match_all("Al Ahli", "Al Ittihad", KO, ambiguous) == []
