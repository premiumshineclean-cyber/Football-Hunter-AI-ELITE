"""football-data.co.uk season files as pandas tables (research side).

One layer with the app: the season code, the kick-off parser, the URL and the disk cache all come from
``football_hunter.data.football_data_uk`` and ``football.sources._http``; nothing is re-implemented here.

Columns added by ``standardise`` (original columns are kept):
    div, season, date (UK-local calendar day, naive), kickoff_utc (NaT when the file has no time),
    home, away, home_key, away_key, fthg, ftag, finished,
    pin_h/d/a, pin_close_h/d/a, pin_over/under, pin_close_over/under (Pinnacle),
    avg_h/d/a, max_h/d/a, avg_over/under, max_over/under
"""

from __future__ import annotations

import argparse
import io
from collections.abc import Callable
from datetime import date, datetime, timezone

import pandas as pd
from football_hunter.data import football_data_uk as FD
from football_hunter.data.teams import canonical_key

from . import _http as H

NAMESPACE = "football_data_uk"

# research column -> candidate file columns (first present wins)
PRICE_COLUMNS: dict[str, tuple[str, ...]] = {
    "pin_h": ("PSH",),
    "pin_d": ("PSD",),
    "pin_a": ("PSA",),
    "pin_close_h": ("PSCH",),
    "pin_close_d": ("PSCD",),
    "pin_close_a": ("PSCA",),
    "pin_over": ("P>2.5",),
    "pin_under": ("P<2.5",),
    "pin_close_over": ("PC>2.5",),
    "pin_close_under": ("PC<2.5",),
    "avg_h": ("AvgH", "BbAvH"),
    "avg_d": ("AvgD", "BbAvD"),
    "avg_a": ("AvgA", "BbAvA"),
    "max_h": ("MaxH", "BbMxH"),
    "max_d": ("MaxD", "BbMxD"),
    "max_a": ("MaxA", "BbMxA"),
    "avg_over": ("Avg>2.5", "BbAv>2.5"),
    "avg_under": ("Avg<2.5", "BbAv<2.5"),
    "max_over": ("Max>2.5", "BbMx>2.5"),
    "max_under": ("Max<2.5", "BbMx<2.5"),
}

Opener = Callable[..., bytes]


def season_of_date(day: date) -> str:
    """Season code such as "2526"; July is the boundary (same function as the app)."""
    return FD.season_code(day)


def season_url(div: str, season: str) -> str:
    return f"{FD.BASE}/mmz4281/{season}/{div}.csv"


def season_bytes(
    div: str,
    season: str,
    opener: Opener | None = None,
    today: date | None = None,
    cache: H.DiskCache | None = None,
) -> bytes:
    """Raw season CSV. Finished seasons are served from / stored in the shared disk cache;
    the current season is always downloaded (it changes every match day)."""
    url = season_url(div, season)
    finished = FD._season_finished(season, today)
    store = (cache or H.DiskCache(NAMESPACE)) if finished else None
    if store is not None:
        body = store.get(url)
        if body:
            return body
    body = (opener or H.fetch_bytes)(url)
    if not body or b"," not in body[:500]:
        raise ValueError(f"{url}: not a CSV file")
    if store is not None:
        store.set(url, body)
    return body


def _kickoff(date_text, time_text) -> pd.Timestamp:
    if not isinstance(date_text, str) or not date_text.strip():
        return pd.NaT
    t = time_text if isinstance(time_text, str) and time_text.strip() else None
    try:
        k = FD.parse_kickoff(date_text, t, default_time=None)
    except ValueError:
        return pd.NaT
    return pd.Timestamp(k) if k is not None else pd.NaT


def _day(date_text) -> pd.Timestamp:
    if not isinstance(date_text, str):
        return pd.NaT
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        ts = pd.to_datetime(date_text.strip(), format=fmt, errors="coerce")
        if not pd.isna(ts):
            return ts
    return pd.NaT


def standardise(
    df: pd.DataFrame, div: str | None = None, season: str | None = None
) -> pd.DataFrame:
    """Add the research columns listed in the module docstring; never guesses a missing kick-off time."""
    out = df.copy()
    times = (
        out["Time"]
        if "Time" in out.columns
        else pd.Series([None] * len(out), index=out.index)
    )
    dates = (
        out["Date"]
        if "Date" in out.columns
        else pd.Series([None] * len(out), index=out.index)
    )
    out["kickoff_utc"] = pd.to_datetime(
        pd.Series(
            [_kickoff(d, t) for d, t in zip(dates, times)],
            index=out.index,
            dtype="object",
        ),
        utc=True,
    )
    out["date"] = pd.to_datetime(
        pd.Series([_day(d) for d in dates], index=out.index, dtype="object")
    )
    if div is not None or "div" not in out.columns:
        out["div"] = div if div is not None else out.get("Div")
    if season is not None:
        out["season"] = season
    home = out.get(
        "HomeTeam", out.get("Home", pd.Series([""] * len(out), index=out.index))
    )
    away = out.get(
        "AwayTeam", out.get("Away", pd.Series([""] * len(out), index=out.index))
    )
    out["home"] = home.fillna("").astype(str).str.strip()
    out["away"] = away.fillna("").astype(str).str.strip()
    out["home_key"] = out["home"].map(canonical_key)
    out["away_key"] = out["away"].map(canonical_key)
    for name, cols in (("fthg", ("FTHG", "HG")), ("ftag", ("FTAG", "AG"))):
        col = next((c for c in cols if c in out.columns), None)
        out[name] = pd.to_numeric(out[col], errors="coerce") if col else float("nan")
    out["finished"] = out["fthg"].notna() & out["ftag"].notna()
    for name, cols in PRICE_COLUMNS.items():
        col = next((c for c in cols if c in out.columns), None)
        values = (
            pd.to_numeric(out[col], errors="coerce")
            if col
            else pd.Series(float("nan"), index=out.index)
        )
        out[name] = values.where(values > 1.0)
    return out


def read_csv_bytes(body: bytes) -> pd.DataFrame:
    return pd.read_csv(
        io.BytesIO(body),
        encoding="utf-8-sig",
        encoding_errors="replace",
        on_bad_lines="skip",
        low_memory=False,
    )


def load_season(div: str, season: str, **kw) -> pd.DataFrame:
    return standardise(
        read_csv_bytes(season_bytes(div, season, **kw)), div=div, season=season
    )


def load_matches(
    divs: list[str] | str, seasons: list[str] | str, **kw
) -> tuple[pd.DataFrame, list[str]]:
    """All requested division x season files in one table; failures are reported, not fatal."""
    divs = [
        d.strip()
        for d in (divs.split(",") if isinstance(divs, str) else divs)
        if d.strip()
    ]
    seasons = [
        s.strip()
        for s in (seasons.split(",") if isinstance(seasons, str) else seasons)
        if s.strip()
    ]
    frames, errors = [], []
    for div in divs:
        for season in seasons:
            try:
                frames.append(load_season(div, season, **kw))
            except (OSError, ValueError, pd.errors.ParserError) as exc:  # one missing file must not lose the others
                errors.append(f"{div} {season}: {type(exc).__name__}: {exc}")
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return df, errors


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description="Load football-data.co.uk season files into one CSV table"
    )
    ap.add_argument(
        "--div", default="E0", help="comma-separated division codes, e.g. E0,SP1"
    )
    ap.add_argument(
        "--seasons",
        default=season_of_date(datetime.now(timezone.utc).date()),
        help="comma-separated, e.g. 2425,2526",
    )
    ap.add_argument("--out", help="write the standardised table to this CSV")
    a = ap.parse_args(argv)
    df, errors = load_matches(a.div, a.seasons)
    print(f"{len(df)} matches; errors: {errors or 'none'}")
    if a.out and not df.empty:
        df.to_csv(a.out, index=False)


if __name__ == "__main__":
    main()
