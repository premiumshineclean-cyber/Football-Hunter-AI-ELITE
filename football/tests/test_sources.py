"""Offline tests for football/sources: every loader reads a saved sample (see samples/README.md)."""
import json
import os
import time
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from football.sources import _http as H
from football.sources import api_football as AF
from football.sources import fbref as FB
from football.sources import football_data_org as FD
from football.sources import football_data_uk as UK
from football.sources import odds_api as OA
from football.sources import understat as US
from football.sources.teams import team_key

SAMPLES = Path(__file__).parent / "samples"


class FakeOpener:
    """Serves one sample for every URL and records what was requested."""

    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
        self.body, self.status, self.headers, self.calls = body, status, headers or {}, []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        return self.status, self.body, self.headers


def sample(name: str) -> bytes:
    return (SAMPLES / name).read_bytes()


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    for mod in (UK, AF, FD, OA, US, FB):
        monkeypatch.setattr(mod, "_cache", H.DiskCache(mod.__name__.rsplit(".", 1)[-1], tmp_path))
        monkeypatch.setattr(mod, "_limiter", H.RateLimiter(0))
    monkeypatch.setattr(H, "CACHE_DIR", tmp_path)
    for var in ("API_FOOTBALL_KEY", "FOOTBALL_DATA_API_KEY", "ODDS_API_KEY"):
        monkeypatch.delenv(var, raising=False)


def budget(tmp_path, name="b", limit=100, period="day", when=None):
    when = when or datetime(2026, 12, 11, tzinfo=timezone.utc)
    return H.Budget(name, limit, period, tmp_path / f"{name}.json", now=lambda: when)


# ---- shared plumbing ---------------------------------------------------------
def test_cache_hit_skips_request_and_ttl_expires(tmp_path):
    op, cache, lim = FakeOpener(b"x"), H.DiskCache("t", tmp_path), H.RateLimiter(0)
    assert H.fetch("https://e.org/a", cache=cache, ttl=60, limiter=lim, opener=op)[0] == b"x"
    H.fetch("https://e.org/a", cache=cache, ttl=60, limiter=lim, opener=op)
    assert len(op.calls) == 1
    p = next(f for f in cache.dir.iterdir() if not f.name.endswith(".meta.json"))  # the body, not its sidecar
    os.utime(p, (time.time() - 120, time.time() - 120))
    H.fetch("https://e.org/a", cache=cache, ttl=60, limiter=lim, opener=op)
    assert len(op.calls) == 2  # expired
    os.utime(p, (0, 0))
    H.fetch("https://e.org/a", cache=cache, ttl=None, limiter=lim, opener=op)
    assert len(op.calls) == 2  # ttl None never expires


def test_secret_params_never_reach_cache_or_errors(tmp_path):
    url = "https://e.org/odds?regions=eu&apiKey=SECRET123"
    assert "SECRET123" not in H.public_url(url) and "regions=eu" in H.public_url(url)
    cache = H.DiskCache("t", tmp_path)
    H.fetch(url, cache=cache, ttl=60, limiter=H.RateLimiter(0), opener=FakeOpener(b"ok"))
    assert cache.get("https://e.org/odds?regions=eu", 60) == b"ok"
    assert not any("SECRET" in p.name for p in tmp_path.rglob("*"))
    with pytest.raises(H.SourceError) as e:
        H.fetch(url.replace("eu", "us"), cache=cache, ttl=60, limiter=H.RateLimiter(0),
                opener=FakeOpener(b"no", status=401))
    assert "SECRET123" not in str(e.value) and "HTTP 401" in str(e.value)


def test_retries_only_transient_errors_and_bills_each_attempt(tmp_path):
    b = budget(tmp_path, limit=10)
    op = FakeOpener(b"", status=503)
    with pytest.raises(H.SourceError):
        H.fetch("https://e.org/x", cache=H.DiskCache("t", tmp_path), ttl=1, limiter=H.RateLimiter(0),
                opener=op, budget=b, retries=2)
    assert len(op.calls) == 3 and b.used() == 3
    op404 = FakeOpener(b"", status=404)
    with pytest.raises(H.SourceError):
        H.fetch("https://e.org/y", cache=H.DiskCache("t", tmp_path), ttl=1, limiter=H.RateLimiter(0),
                opener=op404, retries=2)
    assert len(op404.calls) == 1


def test_rate_limiter_spaces_requests():
    now, slept = [100.0], []
    lim = H.RateLimiter(6.5, clock=lambda: now[0], sleep=lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)))
    lim.wait()
    now[0] += 2.0
    lim.wait()
    assert slept == [pytest.approx(4.5)]


def test_budget_limits_resets_and_adopts(tmp_path):
    b = budget(tmp_path, limit=3)
    b.spend(2)
    with pytest.raises(H.BudgetExceeded):
        b.spend(2)
    assert b.remaining() == 1
    b.adopt(3)
    assert b.used() == 3
    b.adopt(1)
    assert b.used() == 3  # never lowered
    tomorrow = budget(tmp_path, limit=3, when=datetime(2026, 12, 12, tzinfo=timezone.utc))
    assert tomorrow.used() == 0
    month = budget(tmp_path, name="m", limit=5, period="month")
    month.spend(5)
    assert budget(tmp_path, name="m", limit=5, period="month",
                  when=datetime(2026, 12, 31, tzinfo=timezone.utc)).used() == 5


# ---- football-data.co.uk -------------------------------------------------------
def test_fdcouk_current_format_uses_average_and_keeps_closing_apart():
    df = UK.standardise(UK.read_csv(sample("fdcouk_E0_2526.csv")), "E0", "2526")
    r = df.iloc[0]
    assert (r.home, r.away, r.date) == ("Liverpool", "Bournemouth", pd.Timestamp("2025-08-15"))
    assert r.finished and (r.fthg, r.ftag, r.ftr) == (4, 2, "H")
    assert (r.odds_h, r.odds_d, r.odds_a, r.odds_src) == (1.31, 5.96, 8.31, "Avg")
    assert (r.close_h, r.close_d, r.close_a, r.close_src) == (1.29, 6.02, 8.68, "AvgC")
    assert r.ou_src == "Avg" and r.closeou_src == "AvgC"


def test_fdcouk_old_format_two_digit_dates_and_betbrain_average():
    df = UK.standardise(UK.read_csv(sample("fdcouk_SP2_1617.csv")), "SP2", "1617")
    assert list(df.date.dt.year) == [2016] * 3 and df.date.iloc[0] == pd.Timestamp("2016-08-19")
    assert set(df.odds_src) == {"BbAv"} and set(df.close_src) == {"PSC"}
    assert df.time.iloc[0] == ""  # old files have no Time column


def test_fdcouk_odds_fallback_one_book_per_row():
    raw = pd.DataFrame({
        "Div": ["X"] * 5, "Date": ["01/01/2020"] * 5, "HomeTeam": list("ABCDE"), "AwayTeam": list("VWXYZ"),
        "FTHG": ["1"] * 5, "FTAG": ["1"] * 5, "FTR": ["D"] * 5,
        "AvgH": ["2.0", "2.0", None, None, None], "AvgD": ["3.4", None, None, None, None],
        "AvgA": ["3.8", "3.8", None, None, None],
        "BbAvH": [None, "2.1", None, None, None], "BbAvD": [None, "3.3", None, None, None],
        "BbAvA": [None, "3.6", None, None, None],
        "B365H": ["9", "9", "2.2", None, None], "B365D": ["9", "9", "3.2", None, None],
        "B365A": ["9", "9", "3.5", None, None],
        "PSH": [None, None, None, "2.3", "1.0"], "PSD": [None, None, None, "3.1", "3.0"],
        "PSA": [None, None, None, "3.4", "4.0"],
    }, dtype=str)
    df = UK.standardise(raw)
    assert list(df.odds_src) == ["Avg", "BbAv", "B365", "PS", ""]
    assert list(df.odds_d[:4]) == [3.4, 3.3, 3.2, 3.1]  # never mixes books within a row
    assert pd.isna(df.odds_d.iloc[4])  # a price of 1.0 is not a price


def test_fdcouk_load_matches_finished_only_and_cache_policy():
    op = FakeOpener(sample("fdcouk_E0_2526.csv"))
    df, err = UK.load_matches(["E0"], ["2526"], opener=op, today=date(2026, 12, 11))
    assert err == [] and len(df) == 3 and df.finished.all()
    assert op.calls[0][0] == "https://www.football-data.co.uk/mmz4281/2526/E0.csv"
    assert UK.season_finished("2526", date(2026, 12, 11)) and not UK.season_finished("2627", date(2026, 12, 11))
    UK.load_matches(["E0"], ["2526"], opener=op, today=date(2026, 12, 11))
    assert len(op.calls) == 1  # finished season: served from disk
    with pytest.raises(ValueError):
        UK.season_bytes("XX", "2526", opener=op)


def test_fdcouk_load_reports_unreadable_files():
    df, err = UK.load_matches(["E0"], ["9999"], opener=FakeOpener(b"", status=404))
    assert df.empty and len(err) == 1 and "HTTP 404" in err[0]


def test_fdcouk_fixtures_are_unplayed():
    fx = UK.load_fixtures(opener=FakeOpener(sample("fdcouk_fixtures.csv")))
    assert len(fx) == 2 and not fx.finished.any() and fx.odds_src.isin(["Avg", "B365", "PS"]).all()
    assert fx.close_src.eq("").all()  # no closing prices before kick-off


def test_season_range():
    assert UK.season_range("1516", "1819") == ["1516", "1617", "1718", "1819"]
    assert UK.season_code(2026) == "2627" and UK.season_code(1999) == "9900"


# ---- API-Football --------------------------------------------------------------
def test_api_football_parsers_and_daily_budget(tmp_path):
    b = budget(tmp_path, "af", limit=2)
    op = FakeOpener(sample("api_football_fixtures.json"))
    fx = AF.fixtures("E0", 2026, opener=op, budget=b)
    assert [f["status"] for f in fx] == ["NS", "FT"]
    assert fx[1]["home_key"] == team_key("Man United") and fx[1]["home_goals"] == 1
    assert "league=39" in op.calls[0][0] and op.calls[0][1]["x-apisports-key"] == "test-key"
    AF.fixtures("E0", 2026, opener=op, budget=b)
    assert b.used() == 1  # second call cached, not billed
    lu = AF.lineups(1208001, opener=FakeOpener(sample("api_football_lineups.json")), budget=b)
    assert lu[0]["formation"] == "4-3-3" and lu[0]["start_xi"] == ["D. Raya", "W. Saliba"]
    with pytest.raises(H.BudgetExceeded):
        AF.injuries(1208001, opener=FakeOpener(sample("api_football_injuries.json")), budget=b)


def test_api_football_injuries_and_error_object(tmp_path):
    inj = AF.injuries(1208001, opener=FakeOpener(sample("api_football_injuries.json")), budget=budget(tmp_path))
    assert inj == [{"fixture_id": 1208001, "team": "Arsenal", "team_key": team_key("Arsenal"),
                    "player": "B. Saka", "type": "Missing Fixture", "reason": "Hamstring Injury"}]
    with pytest.raises(H.SourceError, match="requests"):
        AF.fixtures("E0", 2025, opener=FakeOpener(sample("api_football_error.json")), budget=budget(tmp_path, "e"))


def test_keyed_sources_need_a_key():
    with pytest.raises(H.MissingKey, match="API_FOOTBALL_KEY"):
        AF.fixtures("E0", 2026)
    with pytest.raises(H.MissingKey, match="FOOTBALL_DATA_API_KEY"):
        FD.matches("E0")
    with pytest.raises(H.MissingKey, match="ODDS_API_KEY"):
        OA.odds("E0")


# ---- football-data.org -----------------------------------------------------------
def test_football_data_org_matches_and_standings():
    op = FakeOpener(sample("football_data_org_matches.json"))
    m = FD.matches("E0", 2026, opener=op)
    assert "competitions/PL/matches" in op.calls[0][0] and op.calls[0][1]["X-Auth-Token"] == "test-key"
    assert m[0]["status"] == "SCHEDULED" and m[0]["home_goals"] is None
    assert m[1]["home_key"] == team_key("Man United") and m[1]["away_key"] == team_key("Newcastle")
    st = FD.standings("E0", opener=FakeOpener(sample("football_data_org_standings.json")))
    assert [r["team_key"] for r in st] == [team_key("Arsenal"), team_key("Man City")]
    assert st[0]["draw"] == 3 and st[0]["played"] == 15


# ---- The Odds API ----------------------------------------------------------------
def test_odds_api_credits_rows_and_shortlist(tmp_path):
    b = budget(tmp_path, "oa", limit=500, period="month")
    op = FakeOpener(sample("odds_api_odds.json"), headers={"x-requests-used": "40"})
    rows = OA.odds("E0", event_ids=["ev1"], opener=op, budget=b)
    assert "eventIds=ev1" in op.calls[0][0] and "markets=h2h%2Ctotals" in op.calls[0][0]
    assert b.used() == 40  # provider's count adopted (it was higher than our 2)
    pin = next(r for r in rows if r["bookmaker"] == "pinnacle")
    assert (pin["odds_h"], pin["odds_d"], pin["odds_a"]) == (1.72, 4.05, 4.9)
    assert (pin["ou_over"], pin["ou_under"]) == (1.83, 2.05)
    uni = next(r for r in rows if r["bookmaker"] == "unibet")
    assert uni["ou_over"] is None  # only the 2.5 line counts
    assert OA.credit_cost(["h2h", "totals"], ["eu", "uk"]) == 4


def test_odds_api_refuses_before_sending_when_out_of_credits(tmp_path):
    b = budget(tmp_path, "oa2", limit=3, period="month")
    b.spend(2)
    op = FakeOpener(sample("odds_api_odds.json"))
    with pytest.raises(H.BudgetExceeded):
        OA.odds("E0", opener=op, budget=b)
    assert op.calls == []


# ---- Understat and FBref -----------------------------------------------------------
def test_understat_parses_escaped_page_with_accents():
    rows = US.parse_matches(sample("understat_league.html"))
    assert len(rows) == 2  # the unplayed match is skipped
    assert rows[0]["home_xg"] == pytest.approx(1.4123) and rows[0]["home_goals"] == 1
    assert rows[1]["home"] == "Atlético Madrid"
    assert US.parse_matches(json.dumps({"dates": json.loads(json.dumps([]))})) == []


def test_understat_error_page_is_a_source_error():
    with pytest.raises(H.SourceError, match="blocked or format changed"):
        US.league_matches("E0", 2025, opener=FakeOpener(b"<html><link href='/css/errors.css'></html>"))


def test_fbref_schedule_table():
    rows = FB.parse_schedule(sample("fbref_schedule.html"))
    assert len(rows) == 2
    assert rows[0]["home_key"] == team_key("Man United") and (rows[0]["home_goals"], rows[0]["away_goals"]) == (1, 1)
    assert rows[0]["home_xg"] == 1.4 and rows[1]["home_goals"] is None and rows[1]["home_xg"] is None


# ---- cross-source team identity ----------------------------------------------------
@pytest.mark.parametrize("names", [
    ("Man United", "Manchester United", "Manchester United FC", "Manchester Utd"),
    ("Newcastle", "Newcastle United", "Newcastle United FC", "Newcastle Utd"),
    ("Man City", "Manchester City", "Manchester City FC"),
    ("Nott'm Forest", "Nottingham Forest", "Nottingham Forest FC"),
    ("Wolves", "Wolverhampton Wanderers", "Wolverhampton Wanderers FC"),
    ("Ath Madrid", "Atletico Madrid", "Atlético Madrid", "Club Atlético de Madrid"),
    ("Ath Bilbao", "Athletic Bilbao", "Athletic Club"),
    ("Betis", "Real Betis", "Real Betis Balompié"),
    ("Sociedad", "Real Sociedad", "Real Sociedad de Fútbol"),
    ("Inter", "Inter Milan", "FC Internazionale Milano", "Internazionale"),
    ("Milan", "AC Milan"),
    ("Bayern Munich", "FC Bayern München", "Bayern"),
    ("Dortmund", "Borussia Dortmund"),
    ("M'gladbach", "Borussia Monchengladbach", "Borussia Mönchengladbach"),
    ("Paris SG", "Paris Saint-Germain", "Paris Saint Germain", "Paris Saint-Germain FC"),
    ("PSV Eindhoven", "PSV"),
    ("Sp Lisbon", "Sporting CP", "Sporting Lisbon"),
])
def test_team_names_from_every_source_share_one_key(names):
    keys = {team_key(n) for n in names}
    assert len(keys) == 1, {n: team_key(n) for n in names}


# ---- data hygiene (football-quant skill, section 10) ----------------------------------------
def test_cache_records_source_and_utc_fetch_time(tmp_path):
    cache = H.DiskCache("odds_api", tmp_path)
    H.fetch("https://e.org/o?regions=eu&apiKey=SECRET9", cache=cache, ttl=60, limiter=H.RateLimiter(0),
            opener=FakeOpener(b"{}"))
    meta = cache.meta("https://e.org/o?regions=eu")
    assert meta["source"] == "odds_api" and meta["url"] == "https://e.org/o?regions=eu"
    assert meta["fetched_at"].endswith("+00:00") and "inferred" not in meta
    assert not any("SECRET9" in p.read_text() for p in tmp_path.rglob("*.meta.json"))
    p = cache._path("https://e.org/o?regions=eu")
    p.with_suffix(".meta.json").unlink()
    assert cache.meta("https://e.org/o?regions=eu")["inferred"] is True
    assert cache.meta("https://e.org/never") is None


def test_kickoff_times_are_stored_in_utc():
    df = UK.standardise(UK.read_csv(sample("fdcouk_E0_2526.csv")), "E0", "2526")
    assert str(df.kickoff_utc.dt.tz) == "UTC"
    assert df.kickoff_utc.iloc[0] == pd.Timestamp("2025-08-15 19:00", tz="UTC")  # 20:00 BST
    winter = UK.standardise(pd.DataFrame({"Div": ["E0"], "Date": ["13/12/2026"], "Time": ["15:00"],
                                          "HomeTeam": ["Arsenal"], "AwayTeam": ["Chelsea"]}))
    assert winter.kickoff_utc.iloc[0] == pd.Timestamp("2026-12-13 15:00", tz="UTC")  # GMT = UTC
    old = UK.standardise(UK.read_csv(sample("fdcouk_SP2_1617.csv")), "SP2", "1617")
    assert old.kickoff_utc.isna().all()  # no Time column: unknown, never guessed


def _sample_team_names() -> set[str]:
    names = set()
    for f in ("fdcouk_E0_2526.csv", "fdcouk_SP2_1617.csv", "fdcouk_fixtures.csv"):
        d = UK.standardise(UK.read_csv(sample(f)))
        names |= set(d.home) | set(d.away)
    names |= {r[k] for r in AF.parse_fixtures(json.loads(sample("api_football_fixtures.json"))) for k in ("home", "away")}
    names |= {r[k] for r in FD.parse_matches(json.loads(sample("football_data_org_matches.json"))) for k in ("home", "away")}
    names |= {r["team"] for r in FD.parse_standings(json.loads(sample("football_data_org_standings.json")))}
    names |= {r[k] for r in OA.parse_odds(json.loads(sample("odds_api_odds.json"))) for k in ("home", "away")}
    names |= {r[k] for r in US.parse_matches(sample("understat_league.html")) for k in ("home", "away")}
    names |= {r[k] for r in FB.parse_schedule(sample("fbref_schedule.html")) for k in ("home", "away")}
    return names


def test_every_name_from_every_source_maps_to_a_known_club():
    from football.sources.teams import unmapped

    names = _sample_team_names()
    assert len(names) > 20
    assert unmapped(names) == []


def test_unknown_names_are_reported_not_silently_accepted():
    from football.sources.teams import unmapped

    assert unmapped(["Arsenal", "Narnia FC", "Arsenal FC", None]) == ["Narnia FC"]


def test_pinnacle_closing_prices_are_kept_apart_from_the_average_close():
    raw = UK.read_csv(sample("fdcouk_E0_2526.csv"))
    df = UK.standardise(raw, "E0", "2526")
    first = raw.iloc[0]
    assert df.pin_close_d.iloc[0] == float(first["PSCD"])
    assert df.pin_close_under.iloc[0] == float(first["PC<2.5"])
    assert df.close_src.iloc[0] == "AvgC"  # the fallback chain is unchanged
    old = UK.standardise(UK.read_csv(sample("fdcouk_SP2_1617.csv")), "SP2", "1617")
    assert {"pin_close_h", "pin_close_over"} <= set(old.columns)
