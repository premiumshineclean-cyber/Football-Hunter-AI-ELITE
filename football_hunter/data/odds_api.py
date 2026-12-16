"""The Odds API adapter (optional key): many bookmakers per fixture in one request.

Multi-bookmaker depth is what makes market consensus, sharp-vs-soft comparison,
line shopping and arbitrage detection possible. Credits are protected: a reserve of
remaining requests is never spent, and responses are cached for
``min_interval_hours`` so on-demand Discord commands do not burn the monthly quota.
"""
from __future__ import annotations

from datetime import datetime

from football_hunter.data.providers import DataUnavailable, OddsQuote, Provider, RateLimiter, source_error

BASE = "https://api.the-odds-api.com/v4"
DEFAULT_SPORTS = ("soccer_epl,soccer_spain_la_liga,soccer_germany_bundesliga,soccer_italy_serie_a,"
                  "soccer_france_ligue_one,soccer_uefa_champs_league")


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def parse_events(events: list) -> list[OddsQuote]:
    out: list[OddsQuote] = []
    for event in events if isinstance(events, list) else []:
        try:
            home, away = event["home_team"], event["away_team"]
            kickoff = _dt(event["commence_time"])
        except (KeyError, TypeError, ValueError):
            continue
        for book in event.get("bookmakers") or []:
            title = book.get("title") or book.get("key")
            if not title:
                continue
            try:
                stamp = _dt(book["last_update"]) if book.get("last_update") else None
            except ValueError:
                stamp = None
            for market in book.get("markets") or []:
                key = market.get("key")
                for outcome in market.get("outcomes") or []:
                    try:
                        price = float(outcome.get("price") or 0)
                    except (TypeError, ValueError):
                        continue
                    if price <= 1.0:
                        continue
                    name = str(outcome.get("name") or "")
                    if key == "h2h":
                        selection = ("home" if name == home else "away" if name == away
                                     else "draw" if name.casefold() in ("draw", "tie") else None)
                        label = "1X2"
                    elif key == "totals" and outcome.get("point") is not None:
                        selection = name.casefold() if name.casefold() in ("over", "under") else None
                        label = f"OU{float(outcome['point']):g}"
                    elif key == "btts":
                        selection = name.casefold() if name.casefold() in ("yes", "no") else None
                        label = "BTTS"
                    else:
                        continue
                    if selection:
                        out.append(OddsQuote(home, away, kickoff, str(title), label, selection, price, stamp))
    return out


class TheOddsAPI(Provider):
    name = "The Odds API"
    base_reliability = 0.86

    def __init__(self, api_key: str, sports: str = DEFAULT_SPORTS, regions: str = "eu,uk",
                 markets: str = "h2h,totals", reserve: int = 50, min_interval_hours: float = 24.0, **kw):
        super().__init__(**kw)
        self.api_key = (api_key or "").strip()
        self.sports = [s.strip() for s in sports.split(",") if s.strip()]
        self.regions = regions
        self.markets = markets
        self.reserve = max(0, reserve)
        self.ttl = max(0.25, min_interval_hours) * 3600
        self.remaining: int | None = None
        self.used: int | None = None
        self.limiter = RateLimiter(20)

    @property
    def configured(self) -> bool:
        return bool(self.api_key) and bool(self.sports)

    @property
    def quota_status(self) -> dict:
        return {"requests_today": self.used or 0, "daily_limit": None, "daily_remaining": self.remaining}

    async def _before_request(self) -> None:
        if self.remaining is not None and self.remaining <= self.reserve:
            raise DataUnavailable(f"{self.name}: تم إيقاف الطلبات للحفاظ على احتياطي الحصة ({self.remaining})", "quota")

    async def _after_response(self, response) -> None:
        headers = {k.lower(): v for k, v in response.headers.items()}
        for header, attr in (("x-requests-remaining", "remaining"), ("x-requests-used", "used")):
            try:
                if header in headers:
                    setattr(self, attr, int(float(headers[header])))
            except ValueError:
                continue

    async def fixtures(self, date_from, date_to):
        return []  # odds-only source; fixtures come from fixture providers

    async def odds(self, sports: list[str] | None = None) -> list[OddsQuote]:
        if not self.configured:
            raise source_error(self.name, "not_configured")
        quotes: list[OddsQuote] = []
        failures: list[DataUnavailable] = []
        for sport in sports or self.sports:
            try:
                data = await self._get(f"{BASE}/sports/{sport}/odds", params={
                    "apiKey": self.api_key, "regions": self.regions, "markets": self.markets,
                    "oddsFormat": "decimal", "dateFormat": "iso"}, ttl=self.ttl)
            except DataUnavailable as exc:
                failures.append(exc)
                if exc.kind in ("credentials", "quota"):
                    break
                continue
            quotes.extend(parse_events(data))
        if failures and not quotes:
            raise failures[0]
        return quotes

    async def odds_for_sport(self, sport: str) -> list[OddsQuote]:
        """Only one competition feed (e.g. the Champions League) to save credits."""
        return await self.odds([sport])
