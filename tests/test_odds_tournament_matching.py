from types import SimpleNamespace

import pytest

from football_hunter.service import _odds_tournament_matches


@pytest.mark.parametrize(
    ("slug", "league_code", "expected"),
    [
        ("england/premier-league", "E0", True),
        ("england/premier-league", "PL", True),
        ("spain/laliga", "SP1", True),
        ("spain/laliga", "PD", True),
        ("germany/bundesliga", "D1", True),
        ("germany/bundesliga", "BL1", True),
        ("italy/serie-a", "I1", True),
        ("italy/serie-a", "SA", True),
        ("france/ligue-1", "F1", True),
        ("france/ligue-1", "FL1", True),
        ("england/premier-league", "218", False),
        ("germany/bundesliga", "78", False),
        ("france/ligue-1", "61", False),
        ("england/premier-league", "BL1", False),
        ("unknown/competition", "E0", False),
    ],
)
def test_tournament_matches_only_trusted_league_codes(
    slug, league_code, expected
):
    provider = SimpleNamespace(tournament_keys={123: slug})
    fixture = SimpleNamespace(
        league=SimpleNamespace(name="Duplicate League Name", code=league_code)
    )

    assert _odds_tournament_matches(provider, 123, fixture) is expected


def test_unknown_tournament_id_is_rejected():
    provider = SimpleNamespace(tournament_keys={})
    fixture = SimpleNamespace(league=SimpleNamespace(code="E0"))

    assert _odds_tournament_matches(provider, 123, fixture) is False


def test_missing_fixture_league_is_rejected():
    provider = SimpleNamespace(
        tournament_keys={123: "england/premier-league"}
    )
    fixture = SimpleNamespace(league=None)

    assert _odds_tournament_matches(provider, 123, fixture) is False


def test_quotes_without_tournament_id_keep_legacy_behavior():
    provider = SimpleNamespace(tournament_keys={})
    fixture = SimpleNamespace(league=None)

    assert _odds_tournament_matches(provider, None, fixture) is True
