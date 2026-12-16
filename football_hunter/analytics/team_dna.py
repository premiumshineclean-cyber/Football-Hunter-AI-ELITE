"""Transparent team-form and style summaries from stored historical results."""
from __future__ import annotations

from datetime import datetime

from football_hunter.analytics.opportunity import ResultIndex, _team_key, form_stats


def _display_stats(stats: dict | None) -> dict | None:
    if stats is None:
        return None
    return {
        "sample": stats["n"],
        "ppg": stats["ppg"],
        "goals_for": stats["gf"],
        "goals_against": stats["ga"],
        "clean_sheet_rate": stats["clean_sheets"],
        "failed_to_score_rate": stats["failed_to_score"],
    }


def analyze_team_dna(index: ResultIndex, team: str, as_of: datetime, recent: int = 10) -> dict:
    """Summarize recent form, venue splits and short-term trend without inventing metrics."""

    if not team or not team.strip():
        raise ValueError("team name is required")
    if recent < 5 or recent > 30:
        raise ValueError("recent window must be between 5 and 30 matches")

    rows = sorted(index.games(team.strip(), as_of), key=lambda row: row.kickoff)
    if len(rows) < 5:
        return {"insufficient": f"لا تتوفر 5 مباريات تاريخية على الأقل للفريق «{team}»؛ المتاح {len(rows)}."}

    selected = rows[-recent:]
    stats = form_stats(team, selected)
    key = _team_key(team)
    home_rows = [row for row in selected if _team_key(row.home) == key]
    away_rows = [row for row in selected if _team_key(row.away) == key]
    home = _display_stats(form_stats(team, home_rows)) if len(home_rows) >= 3 else None
    away = _display_stats(form_stats(team, away_rows)) if len(away_rows) >= 3 else None

    form = []
    for row in selected[-5:]:
        goals_for = row.hg if _team_key(row.home) == key else row.ag
        goals_against = row.ag if _team_key(row.home) == key else row.hg
        form.append("W" if goals_for > goals_against else "D" if goals_for == goals_against else "L")

    trend = None
    if len(selected) >= 10:
        previous = form_stats(team, selected[-10:-5])
        latest = form_stats(team, selected[-5:])
        trend = {
            "ppg_delta": latest["ppg"] - previous["ppg"],
            "goals_for_delta": latest["gf"] - previous["gf"],
            "goals_against_delta": latest["ga"] - previous["ga"],
        }

    return {
        "team": team.strip(),
        "sample": stats["n"],
        "form": "-".join(form),
        "ppg": stats["ppg"],
        "goals_for": stats["gf"],
        "goals_against": stats["ga"],
        "clean_sheet_rate": stats["clean_sheets"],
        "failed_to_score_rate": stats["failed_to_score"],
        "home": home,
        "away": away,
        "trend": trend,
    }
