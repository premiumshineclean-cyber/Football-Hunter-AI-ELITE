from datetime import datetime, timedelta, timezone

from football_hunter.analytics.opportunity import Result, ResultIndex
from football_hunter.analytics.team_dna import analyze_team_dna


def test_team_dna_reports_recent_form_venue_splits_and_trend():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []
    for day in range(12):
        if day % 2:
            rows.append(Result(start + timedelta(days=day), "League", "Rival", "Alpha", 0, 2))
        else:
            rows.append(Result(start + timedelta(days=day), "League", "Alpha", "Rival", 2, 0))
    report = analyze_team_dna(ResultIndex(rows), "Alpha", start + timedelta(days=20))
    assert report["sample"] == 10
    assert report["form"] == "W-W-W-W-W"
    assert report["ppg"] == 3
    assert report["home"]["sample"] >= 3
    assert report["away"]["sample"] >= 3
    assert report["trend"]["ppg_delta"] == 0


def test_team_dna_does_not_use_future_or_late_fetched_results():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = [
        Result(start + timedelta(days=day), "League", "Alpha", "Rival", 1, 0,
               start + timedelta(days=day + 10))
        for day in range(8)
    ]
    report = analyze_team_dna(ResultIndex(rows), "Alpha", start + timedelta(days=5))
    assert "insufficient" in report


def test_team_dna_reports_insufficient_history():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = [Result(start, "League", "Alpha", "Beta", 1, 0)]
    report = analyze_team_dna(ResultIndex(rows), "Alpha", start + timedelta(days=2))
    assert "insufficient" in report
