"""R0.7: one football-data.co.uk layer. The app's loader (async, fixtures/odds objects) and
football/sources (tables for research) share one season code, one kick-off parser and one disk cache."""
from datetime import date, datetime, timezone

import httpx
import pandas as pd
import pytest

from football.sources import _http as H
from football.sources import football_data_uk as UK
from football_hunter.analytics.backtest import season_of
from football_hunter.data import football_data_uk as FD

CSV = ("Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,AvgH,AvgD,AvgA\n"
       "E0,16/08/2024,20:00,Man United,Fulham,1,0,H,1.6,4.2,5.5\n")


def test_one_season_code_with_a_july_boundary():
    assert FD.season_code(date(2025, 7, 1)) == "2526" and FD.season_code(date(2025, 6, 30)) == "2425"
    assert season_of(datetime(2025, 7, 26, tzinfo=timezone.utc)) == "2526"
    assert UK.season_of_date(date(2025, 7, 26)) == "2526"


def test_one_kickoff_parser_and_no_guessed_time_in_research_tables():
    assert FD.parse_kickoff("16/08/2024", "20:00") == datetime(2024, 8, 16, 19, 0, tzinfo=timezone.utc)
    assert FD.parse_kickoff("16/08/24", None, default_time=None) is None
    assert FD.parse_kickoff("16/08/24", None) == datetime(2024, 8, 16, 14, 0, tzinfo=timezone.utc)  # app: 15:00 UK
    df = UK.standardise(pd.DataFrame({"Div": ["E0", "E0"], "Date": ["16/08/2024", "17/08/24"],
                                      "Time": ["20:00", None], "HomeTeam": ["A", "B"], "AwayTeam": ["C", "D"]}))
    assert df.kickoff_utc.iloc[0] == pd.Timestamp("2024-08-16 19:00", tz="UTC")
    assert pd.isna(df.kickoff_utc.iloc[1])


@pytest.fixture
def cache_root(tmp_path, monkeypatch):
    root = tmp_path / "fd_cache"
    monkeypatch.setenv("FOOTBALL_CACHE_DIR", str(root))
    return root


def _offline():
    def handler(request):
        raise AssertionError(f"network used: {request.url}")
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_app_reads_finished_seasons_from_the_shared_disk_cache(cache_root):
    url = f"{FD.BASE}/mmz4281/2425/E0.csv"
    H.DiskCache("football_data_uk", cache_root).set(url, CSV.encode())
    rows = await FD.FootballDataUK("E0", client=_offline()).season_rows("E0", "2425")
    assert rows[0]["HomeTeam"] == "Man United"


async def test_app_stores_finished_seasons_where_research_code_finds_them(cache_root):
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=CSV)))
    await FD.FootballDataUK("E0", client=client).season_rows("E0", "2425")
    def no_network(*a, **k):
        raise AssertionError("network used")
    body = UK.season_bytes("E0", "2425", opener=no_network, today=date(2026, 12, 11),
                           cache=H.DiskCache("football_data_uk", cache_root))
    assert body.decode().startswith("Div,Date")


async def test_current_season_is_not_frozen_on_disk(cache_root):
    current = FD.season_code(datetime.now(timezone.utc).date())
    calls = []
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: calls.append(1) or httpx.Response(200, text=CSV)))
    await FD.FootballDataUK("E0", client=client).season_rows("E0", current)
    assert calls and not [p for p in cache_root.rglob("*") if p.is_file()]
