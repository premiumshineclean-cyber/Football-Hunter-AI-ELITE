"""football-data.co.uk: historical results with bookmaker odds, and upcoming fixtures (no key).

    season file   https://www.football-data.co.uk/mmz4281/<season>/<league>.csv   (season "2526")
    fixtures      https://www.football-data.co.uk/fixtures.csv

Odds columns differ between seasons and files, so each market is read from the first source that
has every outcome of that row (one book per row, never mixed):

    1X2 (bet price)   AvgH/D/A  ->  BbAvH/D/A  ->  B365H/D/A  ->  PSH/D/A
    O/U 2.5           Avg>2.5/Avg<2.5  ->  BbAv>2.5/BbAv<2.5  ->  B365>2.5/B365<2.5
    closing 1X2       AvgCH/D/A  ->  PSCH/D/A  ->  B365CH/D/A          (CLV analysis only)
    closing O/U 2.5   AvgC>2.5/AvgC<2.5  ->  PC>2.5/PC<2.5  ->  B365C>2.5/B365C<2.5

The non-closing columns are the prices football-data collects before kick-off (Friday afternoon
for weekend games, Tuesday for midweek). Closing columns are kept in ``close_*`` and must never
be used as the price a bet was struck at.

Cache: a finished season never expires; the current season refreshes after 12 h and
``fixtures.csv`` after 30 min. One request per second at most.
"""
from __future__ import annotations

import io
from datetime import date

import pandas as pd

from football_hunter.data import football_data_uk as FD

from . import _http as H
from .teams import team_key

BASE = "https://www.football-data.co.uk"
LEAGUES = {
    "E0", "E1", "E2", "E3", "EC", "SC0", "SC1", "SC2", "SC3", "D1", "D2", "I1", "I2",
    "SP1", "SP2", "F1", "F2", "N1", "B1", "P1", "T1", "G1",
}
ODDS_1X2 = [("Avg", ("AvgH", "AvgD", "AvgA")), ("BbAv", ("BbAvH", "BbAvD", "BbAvA")),
            ("B365", ("B365H", "B365D", "B365A")), ("PS", ("PSH", "PSD", "PSA"))]
ODDS_OU = [("Avg", ("Avg>2.5", "Avg<2.5")), ("BbAv", ("BbAv>2.5", "BbAv<2.5")),
           ("B365", ("B365>2.5", "B365<2.5"))]
CLOSE_1X2 = [("AvgC", ("AvgCH", "AvgCD", "AvgCA")), ("PSC", ("PSCH", "PSCD", "PSCA")),
             ("B365C", ("B365CH", "B365CD", "B365CA"))]
CLOSE_OU = [("AvgC", ("AvgC>2.5", "AvgC<2.5")), ("PC", ("PC>2.5", "PC<2.5")),
            ("B365C", ("B365C>2.5", "B365C<2.5"))]

_cache = H.DiskCache("football_data_uk")
season_of_date = FD.season_code  # one season code for both loaders (July boundary)
_limiter = H.RateLimiter(1.0)


def season_code(start_year: int) -> str:
    return f"{start_year % 100:02d}{(start_year + 1) % 100:02d}"


def season_range(first: str, last: str) -> list[str]:
    a, b = 2000 + int(first[:2]), 2000 + int(last[:2])
    return [season_code(y) for y in range(a, b + 1)]


def season_finished(season: str, today: date | None = None) -> bool:
    """A season's file stops changing after its summer (1 August of its end year)."""
    end_year = 2000 + int(season[2:])
    return (today or date.today()) >= date(end_year, 8, 1)


def season_bytes(league: str, season: str, opener=None, today: date | None = None,
                 cache: H.DiskCache | None = None) -> bytes:
    if league not in LEAGUES:
        raise ValueError(f"unknown league {league!r}")
    ttl = None if season_finished(season, today) else 12 * 3600
    body, _ = H.fetch(f"{BASE}/mmz4281/{season}/{league}.csv", cache=cache or _cache, ttl=ttl,
                      limiter=_limiter, opener=opener)
    return body


def fixtures_bytes(opener=None) -> bytes:
    body, _ = H.fetch(f"{BASE}/fixtures.csv", cache=_cache, ttl=1800, limiter=_limiter, opener=opener)
    return body


def read_csv(body: bytes) -> pd.DataFrame:
    text = body.decode("utf-8-sig", errors="replace")
    df = pd.read_csv(io.StringIO(text), dtype=str, on_bad_lines="skip")
    df.columns = [c.strip() for c in df.columns]
    df = df.dropna(how="all")
    return df[df.get("HomeTeam", pd.Series(dtype=str)).notna()] if "HomeTeam" in df else df.iloc[0:0]


def _num(df: pd.DataFrame, col: str) -> pd.Series:
    if col not in df:
        return pd.Series(float("nan"), index=df.index)
    return pd.to_numeric(df[col], errors="coerce")


def _pick(df: pd.DataFrame, chain, names: list[str]) -> pd.DataFrame:
    """Per row, the first source in ``chain`` with every price present and > 1."""
    out = pd.DataFrame(float("nan"), index=df.index, columns=names)
    src = pd.Series("", index=df.index, dtype=object)
    for label, cols in chain:
        vals = pd.concat([_num(df, c) for c in cols], axis=1)
        vals.columns = names
        ok = (vals > 1).all(axis=1) & (src == "")
        out.loc[ok] = vals.loc[ok]
        src.loc[ok] = label
    out[names[0].rsplit("_", 1)[0] + "_src"] = src
    return out


def _dates(s: pd.Series) -> pd.Series:
    d = pd.to_datetime(s, format="%d/%m/%Y", errors="coerce")
    short = d.isna() & s.notna()
    d.loc[short] = pd.to_datetime(s[short], format="%d/%m/%y", errors="coerce")
    return d


def _kickoff_utc(day: pd.Series, hhmm: pd.Series) -> pd.Series:
    """UK-local date and time to UTC with the app's parser (one parser for both loaders); NaT when the
    file has no time: never guessed."""
    def one(d, t):
        if pd.isna(d) or not isinstance(t, str) or not t.strip():
            return None
        try:
            return FD.parse_kickoff(d.strftime("%d/%m/%Y"), t, default_time=None)
        except ValueError:
            return None
    return pd.to_datetime([one(d, t) for d, t in zip(day, hhmm)], utc=True).to_series(index=day.index)


def standardise(df: pd.DataFrame, league: str | None = None, season: str | None = None) -> pd.DataFrame:
    """One tidy row per match. ``finished`` is True when full-time goals are known."""
    if df.empty:
        return pd.DataFrame()
    out = pd.DataFrame(index=df.index)
    out["league"] = df["Div"].str.strip() if "Div" in df else league
    if league is not None:
        out["league"] = out["league"].fillna(league)
    out["season"] = season
    out["date"] = _dates(df["Date"].str.strip())
    out["time"] = df["Time"].str.strip() if "Time" in df else ""
    out["kickoff_utc"] = _kickoff_utc(out["date"], out["time"])
    out["home"] = df["HomeTeam"].str.strip()
    out["away"] = df["AwayTeam"].str.strip()
    out["home_key"] = out["home"].map(team_key)
    out["away_key"] = out["away"].map(team_key)
    out["fthg"] = _num(df, "FTHG")
    out["ftag"] = _num(df, "FTAG")
    out["finished"] = out["fthg"].notna() & out["ftag"].notna()
    out["ftr"] = df["FTR"].str.strip() if "FTR" in df else None
    out.loc[~out["finished"], "ftr"] = None
    out = out.join(_pick(df, ODDS_1X2, ["odds_h", "odds_d", "odds_a"]))
    out = out.join(_pick(df, ODDS_OU, ["ou_over", "ou_under"]))
    out = out.join(_pick(df, CLOSE_1X2, ["close_h", "close_d", "close_a"]))
    out = out.join(_pick(df, CLOSE_OU, ["closeou_over", "closeou_under"]))
    for c in ("PSH", "PSD", "PSA"):
        out[c.lower()] = _num(df, c)
    # Pinnacle's own closing prices, kept apart from the close_* fallback chain: closing-line
    # value is measured against Pinnacle only, never against the market average.
    for src, col in (("PSCH", "pin_close_h"), ("PSCD", "pin_close_d"), ("PSCA", "pin_close_a"),
                     ("PC>2.5", "pin_close_over"), ("PC<2.5", "pin_close_under")):
        v = _num(df, src)
        out[col] = v.where(v > 1)
    out = out[out["date"].notna()]
    return out.sort_values(["date", "time", "home"], kind="stable").reset_index(drop=True)


def load_matches(leagues, seasons, finished_only: bool = True, opener=None,
                 today: date | None = None) -> tuple[pd.DataFrame, list[str]]:
    """All requested league-seasons in one frame, plus a list of files that could not be read."""
    frames, errors = [], []
    for lg in leagues:
        for s in seasons:
            try:
                frames.append(standardise(read_csv(season_bytes(lg, s, opener, today)), lg, s))
            except H.SourceError as e:
                errors.append(f"{lg} {s}: {e}")
    df = pd.concat([f for f in frames if not f.empty], ignore_index=True) if frames else pd.DataFrame()
    if finished_only and not df.empty:
        df = df[df["finished"]].reset_index(drop=True)
    return df, errors


def load_fixtures(opener=None) -> pd.DataFrame:
    df = standardise(read_csv(fixtures_bytes(opener)))
    return df[~df["finished"]].reset_index(drop=True) if not df.empty else df
