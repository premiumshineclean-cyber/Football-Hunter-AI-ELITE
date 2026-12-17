"""Football data provider adapters with retries, caching, rate limiting and freshness checks."""
import abc
import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

log = logging.getLogger("football_hunter.data")


class DataUnavailable(Exception):
    """Raised when a source fails; callers must report it rather than invent data."""

    def __init__(self, message: str, kind: str = "unavailable"):
        super().__init__(message)
        self.kind = kind


ERROR_MESSAGES = {
    "unavailable": "المصدر غير متاح حالياً",
    "quota": "تجاوز حد طلبات المصدر",
    "credentials": "مفتاح المصدر غير صالح أو غير مصرح",
    "credentials_or_coverage": "المفتاح غير مصرح أو الخطة لا تغطي الطلب",
    "coverage": "التغطية غير متاحة ضمن خطة المصدر",
    "not_configured": "لم يُضبط مفتاح المصدر",
}


def source_error(name: str, kind: str) -> DataUnavailable:
    return DataUnavailable(f"{name}: {ERROR_MESSAGES[kind]}", kind)


@dataclass
class FixtureData:
    source: str
    external_id: str
    league_code: str
    league_name: str
    home: str
    away: str
    kickoff: datetime
    status: str
    home_goals: int | None
    away_goals: int | None
    fetched_at: datetime
    home_shots: int | None = None
    away_shots: int | None = None
    home_shots_target: int | None = None
    away_shots_target: int | None = None
    home_corners: int | None = None
    away_corners: int | None = None
    home_yellows: int | None = None
    away_yellows: int | None = None
    home_reds: int | None = None
    away_reds: int | None = None
    home_fouls: int | None = None
    away_fouls: int | None = None
    home_half_goals: int | None = None   # goals at half time
    away_half_goals: int | None = None


class TTLCache:
    def __init__(self):
        self._d: dict = {}

    def get(self, key):
        v = self._d.get(key)
        if v and v[0] > time.monotonic():
            return v[1]
        return None

    def set(self, key, value, ttl: float):
        self._d[key] = (time.monotonic() + ttl, value)


class RateLimiter:
    def __init__(self, per_minute: int):
        self.interval = 60 / per_minute
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def wait(self):
        async with self._lock:
            delay = self._last + self.interval - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._last = time.monotonic()


DATA_USER_AGENT = "FootballHunterBot/2.0 (football research)"


class Provider(abc.ABC):
    name: str
    base_reliability: float = 0.7
    # Keyed APIs never follow redirects so a key header cannot be forwarded to another host.
    # Public, keyless files/feeds opt in (hosts move files and switch www/https).
    follow_redirects: bool = False
    user_agent: str | None = None

    def __init__(self, client: httpx.AsyncClient | None = None, retries: int = 3, backoff: float = 1.0):
        self.client = client or httpx.AsyncClient(
            timeout=20 if self.follow_redirects else 15, follow_redirects=self.follow_redirects,
            headers={"User-Agent": self.user_agent} if self.user_agent else None)
        self.retries = retries
        self.backoff = backoff
        self.cache = TTLCache()
        self.successes = 0
        self.failures = 0
        self.last_error: str | None = None
        self.last_success_at: datetime | None = None
        self.last_response_headers: dict[str, str] = {}
        self.limiter: RateLimiter | None = None

    @property
    def reliability(self) -> float:
        total = self.successes + self.failures
        if not total:
            return self.base_reliability
        return 0.5 * self.base_reliability + 0.5 * self.successes / total

    async def _before_request(self) -> None:
        """Hook for provider-specific request guards and accounting."""

    async def _after_response(self, response: httpx.Response) -> None:
        """Hook for provider-specific response headers and quota metadata."""

    @property
    @abc.abstractmethod
    def configured(self) -> bool: ...

    @abc.abstractmethod
    async def fixtures(self, date_from: datetime, date_to: datetime) -> list[FixtureData]: ...

    async def _get(self, url: str, headers=None, params=None, ttl: float = 300, as_text: bool = False):
        key = (url, tuple(sorted((params or {}).items())), as_text)
        if (hit := self.cache.get(key)) is not None:
            return hit
        kind = "unavailable"
        detail: str | None = None
        for attempt in range(self.retries):
            try:
                if self.limiter is not None:
                    await self.limiter.wait()
                await self._before_request()
                r = await self.client.get(url, headers=headers, params=params)
                self.last_response_headers = dict(r.headers)
                await self._after_response(r)
                if r.status_code == 429 or r.status_code >= 500:
                    raise httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
                r.raise_for_status()
                data = decode_text(r.content, r.headers.get("content-type")) if as_text else r.json()
                self.successes += 1
                self.last_success_at = datetime.now(timezone.utc)
                self.last_error = None
                self.cache.set(key, data, ttl)
                return data
            except (httpx.HTTPError, ValueError) as e:
                status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else None
                kind = ("credentials" if status == 401 else
                        "credentials_or_coverage" if status == 403 else
                        "coverage" if status == 404 else
                        "quota" if status == 429 else "unavailable")
                if isinstance(e, httpx.HTTPStatusError):
                    detail = " ".join(e.response.text.split())[:180] or None
                    if not detail:
                        # An empty body must still say what happened (e.g. a redirect or a 5xx).
                        location = e.response.headers.get("location", "")
                        target = (urlsplit(location).netloc or location[:80]) if location else ""
                        detail = f"HTTP {status}" + (f" → {target}" if target else "")
                    secret = getattr(self, "api_key", "")
                    if secret and detail:
                        detail = detail.replace(secret, "[redacted]")
                elif isinstance(e, httpx.TransportError):
                    detail = f"خطأ اتصال ({type(e).__name__})"
                if status in (400, 401, 403, 404) or (status is not None and 300 <= status < 400):
                    break  # not transient: retrying cannot help
                if attempt + 1 < self.retries:
                    await asyncio.sleep(self.backoff * 2 ** attempt)
        self.failures += 1
        error = DataUnavailable(f"{self.name}: {detail}", kind) if detail else source_error(self.name, kind)
        self.last_error = str(error)
        log.warning("source %s failed: %s", self.name, kind)
        raise error


def decode_text(content: bytes, content_type: str | None = None) -> str:
    """Decode a text payload: declared charset, then UTF-8 (with BOM), then Windows code pages."""
    declared = None
    if content_type and "charset=" in content_type.lower():
        declared = content_type.lower().split("charset=", 1)[1].split(";")[0].strip().strip('"')
    for encoding in filter(None, (declared, "utf-8-sig", "cp1252", "cp1256", "latin-1")):
        try:
            return content.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return content.decode("utf-8", errors="replace")


class FootballDataOrg(Provider):
    """football-data.org v4 adapter; coverage and rate limits depend on the account response."""
    name = "football-data.org"
    base_reliability = 0.85
    URL = "https://api.football-data.org/v4/matches"

    def __init__(self, api_key: str, **kw):
        super().__init__(**kw)
        self.api_key = api_key.strip()
        self.limiter = RateLimiter(10)

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    MAX_WINDOW_DAYS = 10  # the API refuses a period longer than this with HTTP 400

    async def fixtures(self, date_from, date_to):
        """Fixtures in a date range, split into windows the API accepts.

        The upstream limit is 10 days and it answers a longer range with a 400 that fails the
        whole sync, so a wider window is fetched in chunks and merged rather than refused.
        """
        if not self.configured:
            raise source_error(self.name, "not_configured")
        span = (date_to.date() - date_from.date()).days
        if span >= self.MAX_WINDOW_DAYS:
            out: list[FixtureData] = []
            seen: set[tuple[str, str]] = set()
            start = date_from
            while start < date_to:
                end = min(date_to, start + timedelta(days=self.MAX_WINDOW_DAYS - 1))
                for item in await self._fixtures_window(start, end):
                    ident = (item.source, item.external_id)
                    if ident not in seen:
                        seen.add(ident)
                        out.append(item)
                start = end + timedelta(days=1)
            return out
        return await self._fixtures_window(date_from, date_to)

    async def _fixtures_window(self, date_from, date_to):
        key = (self.URL, tuple(sorted({"dateFrom": date_from.date().isoformat(),
                                      "dateTo": date_to.date().isoformat()}.items())), False)
        previous_success = self.last_success_at
        data = await self._get(self.URL, headers={"X-Auth-Token": self.api_key},
                               params={"dateFrom": date_from.date().isoformat(),
                                       "dateTo": date_to.date().isoformat()})
        if not isinstance(data, dict) or not isinstance(data.get("matches"), list):
            self.cache.set(key, None, 0)
            self.successes -= 1
            self.failures += 1
            self.last_success_at = previous_success
            self.last_error = str(source_error(self.name, "unavailable"))
            raise source_error(self.name, "unavailable")
        now = datetime.now(timezone.utc)
        out = []
        for m in data.get("matches", []):
            try:
                if not isinstance(m, dict):
                    raise ValueError("match must be an object")
                home_team, away_team = m.get("homeTeam"), m.get("awayTeam")
                competition = m.get("competition")
                if not isinstance(home_team, dict) or not isinstance(away_team, dict):
                    raise ValueError("missing team object")
                if not isinstance(competition, dict):
                    raise ValueError("missing competition object")
                home, away = home_team.get("name"), away_team.get("name")
                if not isinstance(home, str) or not home.strip() or not isinstance(away, str) or not away.strip():
                    raise ValueError("missing team name")
                external_id, utc_date, status = m.get("id"), m.get("utcDate"), m.get("status")
                if external_id is None or not isinstance(utc_date, str) or not isinstance(status, str):
                    raise ValueError("missing fixture identity or kickoff")
                league_code = str(competition.get("code") or competition.get("id") or "UNKNOWN")
                league_name = str(competition.get("name") or league_code)
                ft = (m.get("score") or {}).get("fullTime") or {}
                out.append(FixtureData(
                    source=self.name, external_id=str(external_id),
                    league_code=league_code, league_name=league_name,
                    home=home.strip(), away=away.strip(),
                    kickoff=datetime.fromisoformat(utc_date.replace("Z", "+00:00")),
                    status=status, home_goals=ft.get("home"), away_goals=ft.get("away"),
                    fetched_at=now))
            except (KeyError, TypeError, ValueError, AttributeError):
                log.warning("skipping malformed match record")
        if data["matches"] and not out:
            self.last_error = str(source_error(self.name, "unavailable"))
            raise source_error(self.name, "unavailable")
        return out


# 2. Bundesliga under football-data.co.uk's code, so both sources share one league and its history.
OPENLIGADB_LEAGUE_CODES = {"BL2": "FDUK-D2"}


class OpenLigaDB(Provider):
    """Keyless OpenLigaDB fixtures/results adapter; it does not claim live match status."""
    name = "OpenLigaDB"
    base_reliability = 0.68
    follow_redirects = True
    user_agent = DATA_USER_AGENT
    BASE_URL = "https://api.openligadb.de/getmatchdata"

    def __init__(self, leagues: str = "bl1", enabled: bool = True,
                 season: int = 0, **kw):
        super().__init__(**kw)
        self.leagues = [x.strip().lower() for x in leagues.split(",") if x.strip()]
        self.enabled = bool(enabled)
        self.season = int(season or 0)
        # Official API guidance asks clients to poll sparingly; stay well below 60/min.
        self.limiter = RateLimiter(20)

    @property
    def configured(self) -> bool:
        return self.enabled and bool(self.leagues)

    def _season_for(self, now: datetime | None = None) -> int:
        if self.season > 0:
            return self.season
        now = now or datetime.now(timezone.utc)
        return now.year if now.month >= 7 else now.year - 1

    @staticmethod
    def _parse_match(record: dict, league: str, now: datetime) -> FixtureData:
        match_id = record.get("matchID")
        home_team, away_team = record.get("team1"), record.get("team2")
        if not isinstance(home_team, dict) or not isinstance(away_team, dict):
            raise ValueError("missing team objects")
        home, away = home_team.get("teamName"), away_team.get("teamName")
        if not isinstance(home, str) or not home.strip():
            raise ValueError("missing home team")
        if not isinstance(away, str) or not away.strip():
            raise ValueError("missing away team")
        kickoff_raw = record.get("matchDateTimeUTC")
        if not isinstance(kickoff_raw, str) or not kickoff_raw.strip():
            raise ValueError("missing UTC kickoff")
        kickoff = datetime.fromisoformat(kickoff_raw.replace("Z", "+00:00"))
        if kickoff.tzinfo is None:
            raise ValueError("UTC kickoff has no timezone")
        kickoff = kickoff.astimezone(timezone.utc)

        finished = record.get("matchIsFinished") is True
        home_goals = away_goals = None
        if finished:
            results = record.get("matchResults") or []
            if isinstance(results, list):
                final_result = next(
                    (r for r in results if isinstance(r, dict)
                     and str(r.get("resultName", "")).strip().lower()
                     in {"endergebnis", "end result", "full time"}),
                    None,
                )
                if final_result is not None:
                    hg, ag = final_result.get("pointsTeam1"), final_result.get("pointsTeam2")
                    if isinstance(hg, int) and isinstance(ag, int):
                        home_goals, away_goals = hg, ag

        return FixtureData(
            source="OpenLigaDB",
            external_id=str(match_id),
            league_code=OPENLIGADB_LEAGUE_CODES.get(str(record.get("leagueShortcut") or league).upper(),
                                                    str(record.get("leagueShortcut") or league).upper()),
            league_name=str(record.get("leagueName") or league.upper()),
            home=home.strip(),
            away=away.strip(),
            kickoff=kickoff,
            status="FINISHED" if finished else "SCHEDULED",
            home_goals=home_goals,
            away_goals=away_goals,
            fetched_at=now,
        )

    async def fixtures(self, date_from: datetime, date_to: datetime) -> list[FixtureData]:
        if not self.configured:
            raise source_error(self.name, "not_configured")

        season = self._season_for()
        now = datetime.now(timezone.utc)
        start = date_from if date_from.tzinfo else date_from.replace(tzinfo=timezone.utc)
        end = date_to if date_to.tzinfo else date_to.replace(tzinfo=timezone.utc)
        start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)

        out: list[FixtureData] = []
        seen: set[str] = set()
        successful_leagues = 0
        last_coverage_error = None
        malformed = 0
        received = 0

        for league in self.leagues:
            url = f"{self.BASE_URL}/{league}/{season}"
            try:
                data = await self._get(url, ttl=900)
            except DataUnavailable as exc:
                if exc.kind == "coverage":
                    last_coverage_error = exc
                    continue
                raise

            if not isinstance(data, list):
                raise source_error(self.name, "unavailable")
            successful_leagues += 1

            for record in data:
                received += 1
                try:
                    if not isinstance(record, dict):
                        raise ValueError("match is not an object")
                    item = self._parse_match(record, league, now)
                    if not start <= item.kickoff <= end:
                        continue
                    if item.external_id in seen:
                        continue
                    seen.add(item.external_id)
                    out.append(item)
                except (KeyError, TypeError, ValueError, AttributeError):
                    malformed += 1

        if successful_leagues == 0 and last_coverage_error is not None:
            raise last_coverage_error
        if received and malformed == received:
            raise source_error(self.name, "unavailable")
        if malformed:
            log.warning("OpenLigaDB skipped %d malformed match records", malformed)
        return out


class OpenMeteo:
    """Weather (no key needed). Returns None when unavailable."""
    URL = "https://api.open-meteo.com/v1/forecast"

    def __init__(self, client: httpx.AsyncClient | None = None):
        self.client = client or httpx.AsyncClient(timeout=10)

    async def forecast(self, lat: float, lon: float) -> dict | None:
        try:
            r = await self.client.get(self.URL, params={"latitude": lat, "longitude": lon,
                                                        "hourly": "temperature_2m,precipitation,wind_speed_10m",
                                                        "forecast_days": 2})
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError):
            return None


def age_hours(fetched_at: datetime) -> float:
    if fetched_at.tzinfo is None:
        fetched_at = fetched_at.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - fetched_at).total_seconds() / 3600




@dataclass
class OddsQuote:
    home: str
    away: str
    kickoff: datetime
    bookmaker: str
    market: str
    selection: str
    odds: float
    # When the price was observed by the source; None means "at fetch time".
    captured_at: datetime | None = None
    # The source's own league id, when it gives one (OddsPapi tournamentId).
    tournament_id: int | None = None



def build_providers(settings) -> list[Provider]:
    """Fixture/result providers. football-data.org stays first (canonical live statuses)."""
    from football_hunter.data.football_data_uk import FootballDataUK
    from football_hunter.data.live_providers import APIFootball, Sportmonks

    providers: list[Provider] = []
    openligadb = OpenLigaDB(
        leagues=getattr(settings, "openligadb_leagues", "bl1"),
        enabled=bool(getattr(settings, "openligadb_enabled", True)),
        season=int(getattr(settings, "openligadb_season", 0) or 0),
    )
    if openligadb.configured:
        providers.append(openligadb)
    primary = FootballDataOrg(settings.football_data_api_key)
    if primary.configured:
        providers.append(primary)
    fduk = FootballDataUK(getattr(settings, "football_data_uk_leagues", ""),
                          enabled=bool(getattr(settings, "football_data_uk_enabled", False)))
    if fduk.configured:
        providers.append(fduk)
    sportmonks = Sportmonks(getattr(settings, "sportmonks_api_key", ""))
    if sportmonks.configured:
        providers.append(sportmonks)
    api_football = APIFootball(getattr(settings, "api_football_key", ""))
    if api_football.configured:
        providers.append(api_football)
    from football_hunter.data.open_sources import (
        ESPNProvider, OpenFootballProvider, OpenMatchdayProvider, StatsBombProvider
    )
    if getattr(settings, "espn_enabled", True):
        providers.append(ESPNProvider(leagues=getattr(settings, "espn_leagues", "") or None))
    if getattr(settings, "openfootball_enabled", True):
        providers.append(OpenFootballProvider(
            files=getattr(settings, "openfootball_files", "")
        ))
    if getattr(settings, "open_matchday_enabled", True):
        providers.append(OpenMatchdayProvider(
            leagues=getattr(settings, "open_matchday_leagues", "")
        ))
    if getattr(settings, "statsbomb_enabled", True):
        providers.append(StatsBombProvider(
            max_competitions=getattr(settings, "statsbomb_max_competitions", 5)
        ))
    return providers


def build_odds_providers(settings, fixture_providers: list[Provider] | None = None) -> list[Provider]:
    """Odds providers. Sharp/live feeds first; the free CSV source is re-used, not duplicated."""
    from football_hunter.data.odds_api import TheOddsAPI
    from football_hunter.data.odds_sources import PinnFeedOdds
    from football_hunter.data.football_data_uk import FootballDataUK

    out: list[Provider] = []
    pinn = PinnFeedOdds(settings.pinnfeed_key)
    if pinn.configured:
        out.append(pinn)
    odds_api = TheOddsAPI(getattr(settings, "odds_api_key", ""), getattr(settings, "odds_api_sports", ""),
                          getattr(settings, "odds_api_regions", "eu,uk"), getattr(settings, "odds_api_markets", "h2h,totals"),
                          reserve=int(getattr(settings, "odds_api_reserve", 50)),
                          min_interval_hours=float(getattr(settings, "odds_api_min_interval_hours", 24.0)))
    if odds_api.configured:
        out.append(odds_api)
    from football_hunter.data.oddspapi import OddsPapi
    oddspapi = OddsPapi(getattr(settings, "oddspapi_key", ""),
                        bookmakers=getattr(settings, "oddspapi_bookmakers", "bet365,1xbet,sbobet"),
                        tournaments=getattr(settings, "oddspapi_tournaments", ""),
                        min_interval_hours=float(getattr(settings, "oddspapi_min_interval_hours", 12.0)),
                        reserve=int(getattr(settings, "oddspapi_reserve", 20)),
                        cache_dir=getattr(settings, "oddspapi_cache_dir", None) or None,
                        usage_path=getattr(settings, "oddspapi_usage_path", None) or None,
                        monthly_limit=int(getattr(settings, "oddspapi_monthly_limit", 250)))
    if oddspapi.configured:
        out.append(oddspapi)
    fduk = next((p for p in fixture_providers or [] if isinstance(p, FootballDataUK)), None)
    if fduk is None:
        candidate = FootballDataUK(getattr(settings, "football_data_uk_leagues", ""),
                                   enabled=bool(getattr(settings, "football_data_uk_enabled", False)))
        fduk = candidate if candidate.configured else None
    if fduk is not None:
        out.append(fduk)
    return out
