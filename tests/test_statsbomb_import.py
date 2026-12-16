
from football_hunter.data.statsbomb_import import aggregate_events, _players_from_lineup, _resolve_side


def test_statsbomb_event_aggregation_by_team():
    events = [
        {
            "team": {"name": "Arsenal FC"},
            "type": {"name": "Shot"},
            "player": {"name": "Player One"},
            "minute": 12,
            "shot": {
                "statsbomb_xg": 0.42,
                "outcome": {"name": "Goal"},
            },
        },
        {
            "team": {"name": "Arsenal FC"},
            "type": {"name": "Pass"},
            "pass": {"outcome": None, "type": {"name": "Corner"}},
        },
        {
            "team": {"name": "Brighton"},
            "type": {"name": "Foul Committed"},
            "foul_committed": {"card": {"name": "Yellow Card"}},
        },
        {
            "team": {"name": "Unknown Team"},
            "type": {"name": "Shot"},
            "shot": {"statsbomb_xg": 0.9},
        },
    ]

    result = aggregate_events(events, "Arsenal FC", "Brighton")

    assert result["home"]["shots"] == 1
    assert result["home"]["goals"] == 1
    assert result["home"]["shots_on_target"] == 1
    assert result["home"]["xg"] == 0.42
    assert result["home"]["passes"] == 1
    assert result["home"]["completed_passes"] == 1
    assert result["home"]["corners"] == 1
    assert result["away"]["fouls"] == 1
    assert result["away"]["yellow_cards"] == 1
    assert result["home"]["event_count"] == 2


def test_statsbomb_empty_events_return_zeroed_team_summaries():
    result = aggregate_events([], "Home", "Away")
    assert result["home"]["shots"] == 0
    assert result["away"]["xg"] == 0.0
    assert result["home"]["key_events"] == []


def test_bayer_leverkusen_matches_short_database_name():
    assert _resolve_side(
        "Bayer Leverkusen", "Leverkusen", "Augsburg"
    ) == "home"
    assert _resolve_side(
        "Augsburg", "Leverkusen", "Augsburg"
    ) == "away"


def test_ambiguous_team_fragment_is_not_guessed():
    assert _resolve_side(
        "United", "Manchester United", "Newcastle United"
    ) is None


def test_statsbomb_flat_lineup_player_format():
    entry = {
        "team_name": "Augsburg",
        "lineup": [{
            "player_id": 3428,
            "player_name": "Example Player",
            "player_nickname": "Example",
            "jersey_number": 7,
            "positions": [{
                "position": "Goalkeeper",
                "from": "00:00",
                "to": "90:00",
            }],
        }],
    }
    players = _players_from_lineup(entry)
    assert len(players) == 1
    assert players[0]["player_id"] == 3428
    assert players[0]["name"] == "Example Player"
    assert players[0]["positions"][0]["position"] == "Goalkeeper"


def test_player_sot_leaders_from_saved_key_events():
    from types import SimpleNamespace
    from football_hunter.data.statsbomb_import import fixture_player_sot_leaders

    class FakeSession:
        def scalars(self, query):
            return [SimpleNamespace(
                team_id=1,
                stats={"key_events": [
                    {"type": "Shot", "player": "Striker A", "outcome": "Saved"},
                    {"type": "Shot", "player": "Striker A", "outcome": "Goal"},
                    {"type": "Shot", "player": "Striker B", "outcome": "Off T"},
                    {"type": "Shot", "player": "Striker B", "outcome": "Saved to Post"},
                ]},
            )]

    fixture = SimpleNamespace(id=9, home_team_id=1, away_team_id=2)
    result = fixture_player_sot_leaders(FakeSession(), fixture)
    assert result["home"] == [{"player": "Striker A", "shots_on_target": 2}, {"player": "Striker B", "shots_on_target": 1}]
    assert result["away"] == []
