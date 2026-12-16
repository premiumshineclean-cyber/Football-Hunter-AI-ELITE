
"""Idempotent StatsBomb event and lineup enrichment."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from football_hunter.db import models as D

SOURCE = "StatsBomb Open Data"


def _team_key(value: str) -> str:
    return "".join(ch for ch in str(value or "").casefold() if ch.isalnum())


def _resolve_side(name: str, home_name: str, away_name: str):
    incoming = _team_key(name)
    if not incoming:
        return None

    names = {
        "home": _team_key(home_name),
        "away": _team_key(away_name),
    }

    exact = [side for side, key in names.items() if key and key == incoming]
    if len(exact) == 1:
        return exact[0]

    # Handles variants such as "Bayer Leverkusen" vs "Leverkusen".
    # Short or ambiguous fragments are deliberately rejected.
    partial = [
        side for side, key in names.items()
        if key and min(len(key), len(incoming)) >= 7
        and (key in incoming or incoming in key)
    ]
    return partial[0] if len(partial) == 1 else None



def _name(obj):
    """Safely extract a StatsBomb nested object's name."""
    return str(obj.get("name") or "") if isinstance(obj, dict) else ""


def _float(value):
    try:
        return float(value) if value is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def aggregate_events(events, home_name: str, away_name: str) -> dict:
    """Create compact team summaries and a key-event timeline from StatsBomb events."""
    result: dict[str, dict[str, Any]] = {}
    for side in ("home", "away"):
        result[side] = {
            "source": SOURCE,
            "event_count": 0,
            "shots": 0,
            "shots_on_target": 0,
            "goals": 0,
            "xg": 0.0,
            "passes": 0,
            "completed_passes": 0,
            "corners": 0,
            "fouls": 0,
            "interceptions": 0,
            "tackles": 0,
            "recoveries": 0,
            "clearances": 0,
            "offsides": 0,
            "yellow_cards": 0,
            "red_cards": 0,
            "key_events": [],
        }

    for event in events if isinstance(events, list) else []:
        team_name = _name(event.get("team"))
        side = _resolve_side(team_name, home_name, away_name)
        if side is None:
            continue

        stats = result[side]
        stats["event_count"] += 1
        event_type = _name(event.get("type"))
        event_type_l = event_type.casefold()
        player = _name(event.get("player"))
        minute = event.get("minute")
        second = event.get("second")
        shot = event.get("shot") or {}
        pass_data = event.get("pass") or {}
        outcome = _name(shot.get("outcome")) or _name(event.get("outcome"))
        card = (
            (event.get("bad_behaviour") or {}).get("card")
            or (event.get("foul_committed") or {}).get("card")
            or {}
        )
        card_name = _name(card)

        if event_type_l == "shot":
            stats["shots"] += 1
            stats["xg"] += _float(shot.get("statsbomb_xg"))
            if outcome.casefold() == "goal":
                stats["goals"] += 1
            if outcome.casefold() in {"goal", "saved", "saved to post"}:
                stats["shots_on_target"] += 1

        elif event_type_l == "pass":
            stats["passes"] += 1
            if not pass_data.get("outcome"):
                stats["completed_passes"] += 1
            if _name(pass_data.get("type")).casefold() == "corner":
                stats["corners"] += 1

        elif event_type_l == "foul committed":
            stats["fouls"] += 1
        elif event_type_l == "interception":
            stats["interceptions"] += 1
        elif event_type_l == "duel":
            if _name((event.get("duel") or {}).get("type")).casefold() == "tackle":
                stats["tackles"] += 1
        elif event_type_l == "ball recovery":
            stats["recoveries"] += 1
        elif event_type_l == "clearance":
            stats["clearances"] += 1
        elif event_type_l == "offside":
            stats["offsides"] += 1

        card_l = card_name.casefold()
        if card_l in {"yellow card", "second yellow"}:
            stats["yellow_cards"] += 1
        if card_l in {"red card", "second yellow"}:
            stats["red_cards"] += 1

        is_key_event = (
            event_type_l in {"shot", "substitution", "penalty"}
            or bool(card_name)
        )
        if is_key_event:
            stats["key_events"].append({
                "minute": minute,
                "second": second,
                "period": event.get("period"),
                "type": event_type,
                "team": team_name,
                "player": player,
                "outcome": outcome or None,
                "card": card_name or None,
                "xg": _float(shot.get("statsbomb_xg")) if shot else None,
            })

    for stats in result.values():
        stats["xg"] = round(stats["xg"], 4)
    return result


def fixture_player_sot_leaders(session, fixture, limit: int = 3):
    """Per-fixture player SoT leaders; empty when StatsBomb event data is absent."""
    rows = list(session.scalars(select(D.MatchStatistic).where(
        D.MatchStatistic.fixture_id == fixture.id,
        D.MatchStatistic.source == SOURCE,
    )))
    by_team: dict[int, dict[str, int]] = {fixture.home_team_id: {}, fixture.away_team_id: {}}
    on_target = {"goal", "saved", "saved to post"}
    for row in rows:
        counts = by_team.get(row.team_id)
        if counts is None:
            continue
        stats = row.stats or {}
        for event in stats.get("key_events", []):
            if str(event.get("type", "")).casefold() != "shot":
                continue
            if str(event.get("outcome") or "").casefold() not in on_target:
                continue
            player = str(event.get("player") or "").strip()
            if player:
                counts[player] = counts.get(player, 0) + 1
    result = {}
    for side, team_id in (("home", fixture.home_team_id), ("away", fixture.away_team_id)):
        ranked = sorted(by_team[team_id].items(), key=lambda item: (-item[1], item[0]))
        result[side] = [
            {"player": name, "shots_on_target": count}
            for name, count in ranked[:max(1, int(limit))]
        ]
    return result


def team_player_sot_rates(session, team_id: int, last_matches: int = 10, limit: int = 3, min_shot_matches: int = 2):
    """Players' shots on target per team match over the team's last stored StatsBomb matches.

    The denominator is every team match in the window, so a player who missed games is rated lower,
    never higher. Empty when no event data is stored for the team.
    """
    rows = list(session.scalars(
        select(D.MatchStatistic).join(D.Fixture, D.Fixture.id == D.MatchStatistic.fixture_id)
        .where(D.MatchStatistic.team_id == team_id, D.MatchStatistic.source == SOURCE)
        .order_by(D.Fixture.kickoff.desc()).limit(max(1, int(last_matches)))))
    if not rows:
        return []
    on_target = {"goal", "saved", "saved to post"}
    totals: dict[str, int] = {}
    shot_matches: dict[str, int] = {}
    for row in rows:
        shooters = set()
        for event in (row.stats or {}).get("key_events", []):
            if str(event.get("type", "")).casefold() != "shot":
                continue
            player = str(event.get("player") or "").strip()
            if not player:
                continue
            shooters.add(player)
            if str(event.get("outcome") or "").casefold() in on_target:
                totals[player] = totals.get(player, 0) + 1
        for player in shooters:
            shot_matches[player] = shot_matches.get(player, 0) + 1
    n = len(rows)
    ranked = sorted(((p, c) for p, c in totals.items() if shot_matches.get(p, 0) >= min_shot_matches),
                    key=lambda item: (-item[1], item[0]))
    return [{"player": p, "shots_on_target": c, "matches": n, "per_match": c / n} for p, c in ranked[:max(1, int(limit))]]


def _upsert_stat(session, fixture_id, team_id, stats, fetched_at):
    rows = list(session.scalars(select(D.MatchStatistic).where(
        D.MatchStatistic.fixture_id == fixture_id,
        D.MatchStatistic.team_id == team_id,
        D.MatchStatistic.source == SOURCE,
    )))
    if rows:
        row = rows[0]
        for duplicate in rows[1:]:
            session.delete(duplicate)
    else:
        row = D.MatchStatistic(
            fixture_id=fixture_id,
            team_id=team_id,
            source=SOURCE,
        )
        session.add(row)
    row.stats = stats
    row.fetched_at = fetched_at


def _upsert_lineup(session, fixture_id, team_id, players, fetched_at):
    rows = list(session.scalars(select(D.Lineup).where(
        D.Lineup.fixture_id == fixture_id,
        D.Lineup.team_id == team_id,
        D.Lineup.source == SOURCE,
    )))
    if rows:
        row = rows[0]
        for duplicate in rows[1:]:
            session.delete(duplicate)
    else:
        row = D.Lineup(
            fixture_id=fixture_id,
            team_id=team_id,
            source=SOURCE,
        )
        session.add(row)
    row.players = players
    row.confirmed = True
    row.fetched_at = fetched_at


def _players_from_lineup(team_entry):
    players = []
    for item in team_entry.get("lineup") or []:
        nested = item.get("player") or {}
        player_name = (
            item.get("player_name")
            or item.get("player_nickname")
            or nested.get("name")
        )
        if not player_name:
            continue

        positions = []
        for pos in item.get("positions") or []:
            if not isinstance(pos, dict):
                continue
            position = pos.get("position")
            if isinstance(position, dict):
                position_name = _name(position)
            else:
                position_name = str(position or "")
            positions.append({
                "position": position_name,
                "from": pos.get("from"),
                "to": pos.get("to"),
                "start_reason": pos.get("start_reason"),
                "end_reason": pos.get("end_reason"),
            })

        players.append({
            "player_id": item.get("player_id") or nested.get("id"),
            "name": player_name,
            "nickname": item.get("player_nickname"),
            "jersey_number": item.get("jersey_number"),
            "positions": positions,
        })
    return players


async def sync_statsbomb_enrichment(session, provider, limit: int = 10):
    """Fetch missing event/lineup data and upsert it without duplicate rows."""
    fixtures = list(session.scalars(
        select(D.Fixture)
        .where(D.Fixture.source == SOURCE)
        .order_by(D.Fixture.kickoff.desc())
        .limit(500)
    ))

    processed = 0
    attempted = 0
    errors = []

    for fixture in fixtures:
        team_ids = {
            "home": fixture.home_team_id,
            "away": fixture.away_team_id,
        }
        team_names = {
            "home": fixture.home_team.name,
            "away": fixture.away_team.name,
        }
        ids = set(team_ids.values())

        stat_rows = list(session.scalars(select(D.MatchStatistic).where(
            D.MatchStatistic.fixture_id == fixture.id,
            D.MatchStatistic.source == SOURCE,
        )))
        lineup_rows = list(session.scalars(select(D.Lineup).where(
            D.Lineup.fixture_id == fixture.id,
            D.Lineup.source == SOURCE,
        )))

        stats_by_team = {row.team_id: row for row in stat_rows}
        lineups_by_team = {row.team_id: row for row in lineup_rows}

        need_stats = any(
            team_id not in stats_by_team
            or int((stats_by_team[team_id].stats or {}).get("event_count", 0)) <= 0
            for team_id in ids
        )
        need_lineups = any(
            team_id not in lineups_by_team
            or not (lineups_by_team[team_id].players or [])
            for team_id in ids
        )
        if not need_stats and not need_lineups:
            continue

        attempted += 1
        wrote = False
        fetched_at = datetime.now(timezone.utc)

        if need_stats:
            try:
                events = await provider.events(fixture.external_id)
                if isinstance(events, list):
                    summaries = aggregate_events(
                        events, team_names["home"], team_names["away"]
                    )
                    if all(summaries[side]["event_count"] > 0 for side in ("home", "away")):
                        for side, team_id in team_ids.items():
                            _upsert_stat(
                                session, fixture.id, team_id,
                                summaries[side], fetched_at
                            )
                        wrote = True
                    else:
                        errors.append(
                            f"match {fixture.external_id}: event team names could not both be matched"
                        )
            except Exception as exc:
                errors.append(
                    f"match {fixture.external_id}: events unavailable ({type(exc).__name__})"
                )

        if need_lineups:
            try:
                lineups = await provider.lineups(fixture.external_id)
                if isinstance(lineups, list):
                    saved_sides = set()
                    for entry in lineups:
                        side = _resolve_side(
                            entry.get("team_name"),
                            team_names["home"],
                            team_names["away"],
                        )
                        if side is None:
                            continue
                        players = _players_from_lineup(entry)
                        if not players:
                            continue
                        _upsert_lineup(
                            session, fixture.id, team_ids[side],
                            players, fetched_at
                        )
                        saved_sides.add(side)

                    if saved_sides == {"home", "away"}:
                        wrote = True
                    else:
                        errors.append(
                            f"match {fixture.external_id}: one or both lineups were empty or unmatched"
                        )
            except Exception as exc:
                errors.append(
                    f"match {fixture.external_id}: lineups unavailable ({type(exc).__name__})"
                )

        if wrote:
            processed += 1
        if attempted >= max(1, limit):
            break

    return processed, errors
