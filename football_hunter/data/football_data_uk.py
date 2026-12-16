"""football-data.co.uk adapter (free, no key).

Provides, for ~20 European divisions plus optional extra countries:

* finished results of the current and previous seasons (much deeper history than a
  60-day API window, which makes every statistical model stronger);
* bookmaker prices for upcoming fixtures (Pinnacle, Bet365, Betfair Exchange, market
  average/maximum, ...) from ``fixtures.csv``;
* closing prices of finished matches, used for an honest ROI / closing-line backtest.

Column names follow the site's notes.txt. Parsing is tolerant: unknown or missing
columns are skipped, and rows without teams/dates are rejected rather than guessed.
Prices from ``fixtures.csv`` are stamped with the file's ``Last-Modified`` time so a
stale file can never look fresh.
"""
from __future__ import annotations

import csv
import hashlib
import io
import logging
import os
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from football_hunter.data.providers import (DATA_USER_AGENT, FixtureData, OddsQuote, Provider, RateLimiter,
                                            source_error)
from football_hunter.data.teams import canonical_key

log = logging.getLogger("football_hunter.data.fduk")
BASE = "https://www.football-data.co.uk"
LONDON = ZoneInfo("Europe/London")

# Division code -> (league code shared with football-data.org where it exists, display name)
DIVISIONS = {
    "E0": ("PL", "Premier League"), "E1": ("ELC", "Championship"), "E2": ("FDUK-E2", "League One"),
    "E3": ("FDUK-E3", "League Two"), "EC": ("FDUK-EC", "National League"),
    "SC0": ("FDUK-SC0", "Scottish Premiership"), "SC1": ("FDUK-SC1", "Scottish Championship"),
    "SC2": ("FDUK-SC2", "Scottish League One"), "SC3": ("FDUK-SC3", "Scottish League Two"),
    "D1": ("BL1", "Bundesliga"), "D2": ("FDUK-D2", "2. Bundesliga"),
    "I1": ("SA", "Serie A"), "I2": ("FDUK-I2", "Serie B"),
    "SP1": ("PD", "Primera Division"), "SP2": ("FDUK-SP2", "Segunda Division"),
    "F1": ("FL1", "Ligue 1"), "F2": ("FDUK-F2", "Ligue 2"),
    "N1": ("DED", "Eredivisie"), "B1": ("FDUK-B1", "Belgian Pro League"), "P1": ("PPL", "Primeira Liga"),
    "T1": ("FDUK-T1", "Super Lig"), "G1": ("FDUK-G1", "Super League Greece"),
}
# "New league" files: one CSV per country with all seasons (closing prices only).
EXTRA_COUNTRIES = {
    "ARG": "Argentina", "AUT": "Austria", "BRA": "Brazil", "CHN": "China", "DNK": "Denmark",
    "FIN": "Finland", "IRL": "Ireland", "JPN": "Japan", "MEX": "Mexico", "NOR": "Norway",
    "POL": "Poland", "ROU": "Romania", "SWE": "Sweden", "SWZ": "Switzerland", "USA": "USA",
}
EXTRA_LEAGUE_CODES = {"BRA": ("BSA", "Campeonato Brasileiro Série A")}
DEFAULT_LEAGUES = "E0,E1,E2,E3,EC,SP1,SP2,D1,D2,I1,I2,F1,F2,N1,P1,B1,T1,G1,SC0,SC1,SC2,SC3,ARG,AUT,BRA,CHN,DNK,FIN,IRL,JPN,MEX,NOR,POL,ROU,SWE,SWZ,USA"

# Bookmaker column prefixes -> bookmaker names.
BOOKS_1X2 = {
    "PS": "Pinnacle", "B365": "Bet365", "BFE": "Betfair Exchange", "BF": "Betfair", "BW": "Bwin",
    "IW": "Interwetten", "WH": "William Hill", "VC": "BetVictor", "LB": "Ladbrokes", "1XB": "1xBet",
    "BMGM": "BetMGM", "BV": "BetVictor", "CL": "Coral", "BFD": "Betfred",
    "Max": "Market Max", "Avg": "Market Average",
}
BOOKS_OU = {"P": "Pinnacle", "B365": "Bet365", "BFE": "Betfair Exchange", "1XB": "1xBet", "GB": "Gamebookers",
            "Max": "Market Max", "Avg": "Market Average"}


def season_code(day) -> str:
    start = day.year if day.month >= 7 else day.year - 1
    return f"{start % 100:02d}{(start + 1) % 100:02d}"


def parse_csv(text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    rows = []
    for row in reader:
        clean = {(k or "").strip().lstrip("﻿"): (v or "").strip() for k, v in row.items() if k}
        if any(clean.values()):
            rows.append(clean)
    return rows


def _float(value: str | None) -> float | None:
    try:
        number = float(value) if value not in (None, "") else None
    except ValueError:
        return None
    return number if number and number > 1.0 else None


def _int(value: str | None) -> int | None:
    try:
        return int(float(value)) if value not in (None, "") else None
    except ValueError:
        return None


def parse_kickoff(date_text: str, time_text: str | None = None,
                  default_time: time | None = time(15, 0)) -> datetime | None:
    """UTC kick-off from the files' UK-local date and time. Without a usable time the app assumes
    ``default_time`` (15:00); research tables pass None and get None instead of a guess."""
    date_text = (date_text or "").strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            day = datetime.strptime(date_text, fmt).date()
            break
        except ValueError:
            continue
    else:
        raise ValueError(f"unrecognised date {date_text!r}")
    clock = default_time
    if time_text:
        try:
            clock = datetime.strptime(time_text.strip(), "%H:%M").time()
        except ValueError:
            pass
    if clock is None:
        return None
    return datetime.combine(day, clock, LONDON).astimezone(timezone.utc)


def external_id(division: str, kickoff: datetime, home: str, away: str) -> str:
    digest = hashlib.sha1(f"{canonical_key(home)}|{canonical_key(away)}".encode()).hexdigest()[:12]
    return f"{division}-{kickoff.astimezone(LONDON):%Y%m%d}-{digest}"


def row_teams(row: dict) -> tuple[str, str]:
    home = row.get("HomeTeam") or row.get("Home") or ""
    away = row.get("AwayTeam") or row.get("Away") or ""
    return home.strip(), away.strip()


def row_quotes(row: dict, home: str, away: str, kickoff: datetime, captured_at: datetime | None,
               closing: bool = False, books: set[str] | None = None) -> list[OddsQuote]:
    """1X2 and over/under 2.5 prices from one CSV row (pre-match or closing columns)."""
    out = []
    tag = "C" if closing else ""
    for prefix, book in BOOKS_1X2.items():
        if books is not None and book not in books:
            continue
        prices = [_float(row.get(f"{prefix}{tag}{side}")) for side in ("H", "D", "A")]
        if all(price is not None for price in prices):
            for selection, price in zip(("home", "draw", "away"), prices):
                out.append(OddsQuote(home, away, kickoff, book, "1X2", selection, float(price or 0), captured_at))
    for prefix, book in BOOKS_OU.items():
        if books is not None and book not in books:
            continue
        over, under = _float(row.get(f"{prefix}{tag}>2.5")), _float(row.get(f"{prefix}{tag}<2.5"))
        if over and under:
            out.append(OddsQuote(home, away, kickoff, book, "OU2.5", "over", over, captured_at))
            out.append(OddsQuote(home, away, kickoff, book, "OU2.5", "under", under, captured_at))
    return out


def _season_finished(season: str, today: date | None = None) -> bool:
    """A season file is final from 1 August of its end year (the next season's files start in July)."""
    try:
        return (today or date.today()) >= date(2000 + int(season[2:]), 8, 1)
    except (ValueError, IndexError):
        return False


def _shared_cache():
    """football/sources' disk cache (FOOTBALL_CACHE_DIR, default football/data/cache)."""
    from football.sources import _http as H
    root = os.environ.get("FOOTBALL_CACHE_DIR")
    return H.DiskCache("football_data_uk", Path(root) if root else None)


class FootballDataUK(Provider):
    name = "football-data.co.uk"
    base_reliability = 0.88
    follow_redirects = True
    user_agent = DATA_USER_AGENT

    def __init__(self, leagues: str | list[str] = DEFAULT_LEAGUES, enabled: bool = True, **kw):
        super().__init__(**kw)
        raw = leagues.split(",") if isinstance(leagues, str) else leagues
        self.leagues = [x.strip() for x in raw if x.strip() in DIVISIONS or x.strip() in EXTRA_COUNTRIES]
        self.enabled = enabled
        self.limiter = RateLimiter(30)
        self.last_modified: dict[str, datetime] = {}

    @property
    def configured(self) -> bool:
        return self.enabled and bool(self.leagues)

    async def _after_response(self, response) -> None:
        header = response.headers.get("last-modified")
        if not header:
            return
        try:
            stamp = parsedate_to_datetime(header)
        except (TypeError, ValueError):
            return
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        try:
            url = str(response.request.url)
        except (AttributeError, RuntimeError):  # responses built without a request (tests)
            return
        self.last_modified[url.split("?")[0]] = stamp

    async def _csv(self, url: str, ttl: float) -> list[dict[str, str]]:
        text = await self._get(url, ttl=ttl, as_text=True)
        if not isinstance(text, str) or "," not in text[:500]:
            raise source_error(self.name, "unavailable")
        return parse_csv(text)

    async def season_rows(self, division: str, season: str, ttl: float = 6 * 3600) -> list[dict[str, str]]:
        """A finished season's file never changes: it is read from and saved to the disk cache shared
        with football/sources, so neither loader downloads it twice. The current season is not frozen."""
        url = f"{BASE}/mmz4281/{season}/{division}.csv"
        disk = _shared_cache() if _season_finished(season) else None
        if disk is not None:
            body = disk.get(url, None)
            if body:
                return parse_csv(body.decode("utf-8-sig", "replace"))
        text = await self._get(url, ttl=ttl, as_text=True)
        if not isinstance(text, str) or "," not in text[:500]:
            raise source_error(self.name, "unavailable")
        if disk is not None:
            disk.set(url, text.encode())
        return parse_csv(text)

    async def extra_rows(self, country: str, ttl: float = 6 * 3600) -> list[dict[str, str]]:
        return await self._csv(f"{BASE}/new/{country}.csv", ttl)

    async def upcoming_rows(self) -> tuple[list[dict[str, str]], datetime]:
        url = f"{BASE}/fixtures.csv"
        rows = await self._csv(url, 1800)
        stamp = self.last_modified.get(url) or datetime.now(timezone.utc)
        return rows, min(stamp, datetime.now(timezone.utc))

    def _fixture(self, row: dict, division: str, now: datetime, finished: bool) -> FixtureData | None:
        home, away = row_teams(row)
        if not home or not away:
            return None
        try:
            kickoff = parse_kickoff(row.get("Date", ""), row.get("Time"))
        except ValueError:
            return None
        if kickoff is None:
            return None
        if division in DIVISIONS:
            code, league = DIVISIONS[division]
        else:
            code, league = EXTRA_LEAGUE_CODES.get(division, (f"FDUK-{division}",
                                                             f"{EXTRA_COUNTRIES.get(division, division)} "
                                                             f"{row.get('League', '')}".strip()))
        hg = _int(row.get("FTHG") or row.get("HG"))
        ag = _int(row.get("FTAG") or row.get("AG"))
        if finished and (hg is None or ag is None):
            return None
        stats = {"home_shots": "HS", "away_shots": "AS", "home_shots_target": "HST", "away_shots_target": "AST",
                 "home_corners": "HC", "away_corners": "AC", "home_yellows": "HY", "away_yellows": "AY",
                 "home_reds": "HR", "away_reds": "AR", "home_fouls": "HF", "away_fouls": "AF",
                 "home_half_goals": "HTHG", "away_half_goals": "HTAG"}
        shots = {field: _int(row.get(column)) if finished else None for field, column in stats.items()}
        return FixtureData(
            source=self.name, external_id=external_id(division, kickoff, home, away), league_code=code,
            league_name=league, home=home, away=away, kickoff=kickoff,
            status="FINISHED" if finished else "SCHEDULED",
            home_goals=hg if finished else None, away_goals=ag if finished else None, fetched_at=now, **shots)

    async def upcoming(self) -> tuple[list[FixtureData], list[OddsQuote]]:
        rows, stamp = await self.upcoming_rows()
        now = datetime.now(timezone.utc)
        fixtures, quotes = [], []
        for row in rows:
            division = row.get("Div", "")
            if division not in self.leagues:
                continue
            fixture = self._fixture(row, division, now, finished=False)
            if fixture is None or fixture.kickoff < now - timedelta(hours=3):
                continue
            fixtures.append(fixture)
            quotes.extend(row_quotes(row, fixture.home, fixture.away, fixture.kickoff, stamp))
        return fixtures, quotes

    async def results(self, seasons: int = 1, closing_books: set[str] | None = None
                      ) -> tuple[list[FixtureData], dict[str, list[OddsQuote]], list[str]]:
        """Finished matches of the latest ``seasons`` seasons with closing prices keyed by external id."""
        now = datetime.now(timezone.utc)
        fixtures: list[FixtureData] = []
        quotes: dict[str, list[OddsQuote]] = {}
        errors: list[str] = []
        closing_books = closing_books or {"Pinnacle", "Market Average"}
        codes = [season_code(now.date() - timedelta(days=365 * k)) for k in range(max(1, seasons))]
        for division in self.leagues:
            try:
                if division in EXTRA_COUNTRIES:
                    rows = await self.extra_rows(division)
                    cutoff = now - timedelta(days=365 * max(1, seasons) + 60)
                else:
                    rows = []
                    for code in codes:
                        try:
                            rows += await self.season_rows(division, code, ttl=6 * 3600 if code == codes[0] else 7 * 86400)
                        except Exception as exc:  # a missing older season must not hide the current one
                            if code == codes[0]:
                                raise
                            log.info("football-data.co.uk %s %s unavailable: %s", division, code, exc)
                    cutoff = None
            except Exception as exc:
                errors.append(f"{self.name} {division}: {exc}")
                continue
            for row in rows:
                fixture = self._fixture(row, division, now, finished=True)
                if fixture is None or (cutoff and fixture.kickoff < cutoff) or fixture.kickoff > now:
                    continue
                fixtures.append(fixture)
                closing = row_quotes(row, fixture.home, fixture.away, fixture.kickoff, fixture.kickoff,
                                     closing=True, books=closing_books)
                if closing:
                    quotes[fixture.external_id] = closing
        if not fixtures and errors:
            raise source_error(self.name, "unavailable")
        return fixtures, quotes, errors

    async def fixtures(self, date_from: datetime, date_to: datetime) -> list[FixtureData]:
        if not self.configured:
            raise source_error(self.name, "not_configured")
        out: list[FixtureData] = []
        now = datetime.now(timezone.utc)
        if date_to > now:
            upcoming, _ = await self.upcoming()
            out += [f for f in upcoming if date_from <= f.kickoff < date_to]
        # Season files are refreshed by the site only every few days, so interactive windows
        # (today/tomorrow/live) never download them; history windows and the daily import do.
        if date_from < now - timedelta(days=2):
            finished, _, _ = await self.results(seasons=1)
            out += [f for f in finished if date_from <= f.kickoff < date_to]
        return out

    async def odds(self) -> list[OddsQuote]:
        if not self.configured:
            raise source_error(self.name, "not_configured")
        _, quotes = await self.upcoming()
        return quotes
