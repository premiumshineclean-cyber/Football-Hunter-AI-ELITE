"""OddsPapi v4 adapter (free plan: 250 requests/month, all bookmakers).

Implemented from the official v4 documentation (oddspapi.io/docs):

* authentication is the ``apiKey`` query parameter; soccer is ``sportId=10``;
* ``/v4/odds-by-tournaments`` returns every upcoming fixture of up to five leagues for
  ONE bookmaker per call; prices sit at
  ``bookmakerOdds[slug].markets[marketId].outcomes[outcomeId].players["0"].price``;
* market/outcome IDs are numeric and are resolved through ``/v4/markets``
  (type, period, line and outcome names), never guessed;
* every call except ``/v4/account`` uses one request of the monthly quota, rejected
  calls included, so there are no automatic retries and the remaining quota is checked
  through the free ``/v4/account`` endpoint before each batch;
* prices from a bookmaker flagged ``bookmakerIsActive: false`` are stale and skipped.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from football_hunter.data.providers import DataUnavailable, OddsQuote, Provider, RateLimiter, source_error

log = logging.getLogger("football_hunter.data.oddspapi")
BASE = "https://api.oddspapi.io/v4"
SOCCER = 10
WEEK = 7 * 86400
DEFAULT_BOOKMAKERS = "bet365,1xbet,sbobet"
DEFAULT_TOURNAMENTS = "england/premier-league,spain/laliga,germany/bundesliga,italy/serie-a,france/ligue-1"
BOOKMAKER_NAMES = {
    "pinnacle+30": "Pinnacle", "pinnacle": "Pinnacle", "bet365": "Bet365", "1xbet": "1xBet", "sbobet": "SBOBet",
    "singbet": "Singbet", "betfair-ex": "Betfair Exchange", "unibet": "Unibet", "bwin": "Bwin",
    "williamhill": "William Hill", "betway": "Betway", "marathonbet": "Marathonbet", "betano": "Betano",
}
EXCHANGES = {"betfair-ex", "polymarket"}


def _dt(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def market_map(markets: list) -> dict[int, tuple[str, dict[int, str]]]:
    """marketId -> (our market label, {outcomeId: our selection}) for the full-time markets we model."""
    out: dict[int, tuple[str, dict[int, str]]] = {}
    for m in markets if isinstance(markets, list) else []:
        try:
            if int(m.get("sportId", SOCCER)) != SOCCER or m.get("playerProp"):
                continue
            if str(m.get("period", "")).lower() != "fulltime":
                continue
            market_id = int(m["marketId"])
            kind = str(m.get("marketType", "")).lower()
            name = str(m.get("marketName", "")).lower()
            outcomes = {int(o["outcomeId"]): str(o.get("outcomeName", "")).strip().lower()
                        for o in m.get("outcomes") or []}
        except (KeyError, TypeError, ValueError):
            continue
        names = set(outcomes.values())
        if kind == "1x2" and names == {"1", "x", "2"}:
            out[market_id] = ("1X2", {oid: {"1": "home", "x": "draw", "2": "away"}[n] for oid, n in outcomes.items()})
        elif names == {"yes", "no"} and (kind == "bothteamsscore" or "both teams" in name):
            out[market_id] = ("BTTS", {oid: n for oid, n in outcomes.items()})
        elif kind == "drawnobet" and names == {"1", "2"}:
            out[market_id] = ("DNB", {oid: {"1": "home", "2": "away"}[n] for oid, n in outcomes.items()})
        elif kind == "totals" and names == {"over", "under"}:
            try:
                line = float(m.get("handicap"))
            except (TypeError, ValueError):
                continue
            # Goal lines only: other stat totals (corners, cards, ...) carry their own marketType.
            if line > 0 and (line * 2) % 2 == 1:
                out[market_id] = (f"OU{line:g}", {oid: n for oid, n in outcomes.items()})
    return out


def parse_odds(payload, markets: dict[int, tuple[str, dict[int, str]]], participants: dict[str, str],
               fetched_at: datetime | None = None) -> list[OddsQuote]:
    """Quotes for not-started fixtures from an odds or odds-by-tournaments response."""
    now = fetched_at or datetime.now(timezone.utc)
    fixtures = payload if isinstance(payload, list) else [payload] if isinstance(payload, dict) else []
    out: list[OddsQuote] = []
    for fx in fixtures:
        if not isinstance(fx, dict) or fx.get("statusId") not in (0, None):
            continue
        kickoff = _dt(fx.get("startTime"))
        try:
            tournament = int(fx["tournamentId"])
        except (KeyError, TypeError, ValueError):
            tournament = None
        home = fx.get("participant1Name") or participants.get(str(fx.get("participant1Id")))
        away = fx.get("participant2Name") or participants.get(str(fx.get("participant2Id")))
        if not kickoff or not home or not away:
            continue
        seen: set[tuple[str, str, str]] = set()
        for slug, book in (fx.get("bookmakerOdds") or {}).items():
            # An inactive bookmaker's prices cannot be refreshed and may be out of date.
            if not isinstance(book, dict) or not book.get("bookmakerIsActive", True) or book.get("suspended"):
                continue
            name = BOOKMAKER_NAMES.get(slug, slug)
            for market_id, market in (book.get("markets") or {}).items():
                try:
                    label, selections = markets[int(market_id)]
                except (KeyError, ValueError):
                    continue
                if not isinstance(market, dict) or market.get("marketActive") is False:
                    continue
                for outcome_id, outcome in (market.get("outcomes") or {}).items():
                    try:
                        selection = selections[int(outcome_id)]
                        player = (outcome.get("players") or {}).get("0") or {}
                        price = float(player.get("price") or 0)
                    except (KeyError, ValueError, TypeError, AttributeError):
                        continue
                    if player.get("active") is False or price <= 1.0 or (name, label, selection) in seen:
                        continue
                    seen.add((name, label, selection))
                    # Active collection confirms an unchanged price was current at fetch time.
                    out.append(OddsQuote(str(home), str(away), kickoff, name, label, selection, price, now,
                                         tournament))
    return out


class OddsPapi(Provider):
    name = "OddsPapi"
    base_reliability = 0.86

    def __init__(self, api_key: str, bookmakers: str = DEFAULT_BOOKMAKERS, tournaments: str = DEFAULT_TOURNAMENTS,
                 min_interval_hours: float = 12.0, reserve: int = 20, cache_dir: str | None = None,
                 usage_path: str | None = None, monthly_limit: int = 250, **kw):
        kw.setdefault("retries", 1)  # every call (even a rejected one) uses quota: never retry automatically
        super().__init__(**kw)
        self.api_key = (api_key or "").strip()
        self.bookmakers = [b.strip() for b in bookmakers.split(",") if b.strip()]
        self.tournaments = [t.strip().lower() for t in tournaments.split(",") if t.strip()]
        self.ttl = max(1.0, min_interval_hours) * 3600
        self.reserve = max(0, reserve)
        self.limiter = RateLimiter(50)  # documented minimum spacing is 1 s for these endpoints
        self.request_limit: int | None = None
        self.request_count: int | None = None
        self.fetched_at: dict = {}
        self.tournament_keys: dict[int, str] = {}  # tournamentId -> configured "category/slug"
        # Optional persistence (MO_MASTER_PLAN.md 3.9): a disk cache so a restart does not refetch,
        # and a monthly request counter so the free plan's 250 requests cannot be overspent.
        if cache_dir:
            from football_hunter.data.request_budget import DiskTTLCache
            self.cache = DiskTTLCache(cache_dir)
        self.budget = None
        if usage_path:
            from football_hunter.data.request_budget import MonthlyBudget
            self.budget = MonthlyBudget(usage_path, monthly_limit, provider=self.name)

    @property
    def configured(self) -> bool:
        return bool(self.api_key) and bool(self.bookmakers) and bool(self.tournaments)

    @property
    def remaining(self) -> int | None:
        server = (None if self.request_limit is None or self.request_count is None
                  else max(0, self.request_limit - self.request_count))
        local = self.budget.remaining if self.budget is not None else None
        known = [r for r in (server, local) if r is not None]
        return min(known) if known else None

    @property
    def quota_status(self) -> dict:
        status: dict[str, object] = {"requests_today": self.request_count or 0, "daily_limit": self.request_limit,
                  "daily_remaining": self.remaining}
        if self.budget is not None:
            status["monthly"] = self.budget.status
        return status

    async def fixtures(self, date_from, date_to):
        return []  # odds-only source; fixtures come from fixture providers

    async def _call(self, path: str, params: dict | None = None, ttl: float = 0):
        query = {"apiKey": self.api_key, **(params or {})}
        url = f"{BASE}/{path}"
        if self.budget is not None and path != "account":  # /v4/account is free
            if self.cache.get((url, tuple(sorted(query.items())), False)) is None:
                self.budget.spend()  # counted before the call: OddsPapi bills rejected calls too
        return await self._get(url, params=query, ttl=ttl)

    async def account(self) -> dict:
        """Free endpoint: plan, request_limit and request_count of the active subscription."""
        data = await self._call("account", ttl=60)
        subs = data.get("subscriptions") if isinstance(data, dict) else None
        active = next((s for s in subs or [] if s.get("is_active")), None) if isinstance(subs, list) else None
        if active:
            try:
                self.request_limit = int(active.get("request_limit"))
                self.request_count = int(active.get("request_count") or 0)
            except (TypeError, ValueError):
                pass
            else:
                if self.budget is not None:
                    self.budget.sync(self.request_count, self.request_limit)
        return active or {}

    async def _markets(self) -> dict[int, tuple[str, dict[int, str]]]:
        mapping = market_map(await self._call("markets", {"language": "en"}, ttl=WEEK))
        if not mapping:
            raise DataUnavailable(f"{self.name}: تعذر قراءة تعريفات الأسواق", "unavailable")
        return mapping

    async def _participants(self) -> dict[str, str]:
        data = await self._call("participants", {"sportId": SOCCER, "language": "en"}, ttl=WEEK)
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    async def tournament_ids(self) -> list[int]:
        numeric = [int(t) for t in self.tournaments if t.isdigit()]
        wanted = [t for t in self.tournaments if not t.isdigit()]
        if not wanted:
            return numeric
        rows = await self._call("tournaments", {"sportId": SOCCER, "language": "en"}, ttl=WEEK)
        found = []
        for key in wanted:
            category, _, slug = key.rpartition("/")
            for row in rows if isinstance(rows, list) else []:
                if str(row.get("tournamentSlug", "")).lower() == slug and (
                        not category or str(row.get("categorySlug", "")).lower() == category):
                    found.append(int(row["tournamentId"]))
                    self.tournament_keys[int(row["tournamentId"])] = key
                    break
            else:
                log.warning("OddsPapi tournament %s not found", key)
        return numeric + found

    def planned_calls(self, n_tournaments: int) -> int:
        calls = 0
        for slug in self.bookmakers:
            size = 3 if slug in EXCHANGES else 5
            calls += -(-n_tournaments // size)
        return calls

    async def odds(self) -> list[OddsQuote]:
        if not self.configured:
            raise source_error(self.name, "not_configured")
        await self.account()
        markets = await self._markets()
        tournaments = await self.tournament_ids()
        if not tournaments:
            raise DataUnavailable(f"{self.name}: لم يُعثر على أي دوري من ODDSPAPI_TOURNAMENTS", "coverage")
        needed = self.planned_calls(len(tournaments))
        # Cached batches cost nothing, so the guard only applies when a refresh is due.
        cached = all(self.cache.get(self._odds_key(slug, chunk)) is not None
                     for slug, chunk in self._batches(tournaments))
        if not cached and self.remaining is not None and self.remaining - needed < self.reserve:
            raise DataUnavailable(f"{self.name}: تم إيقاف الطلبات للحفاظ على احتياطي الحصة الشهرية "
                                  f"(المتبقي {self.remaining})", "quota")
        participants = await self._participants()
        quotes: list[OddsQuote] = []
        failures: list[DataUnavailable] = []
        for slug, chunk in self._batches(tournaments):
            key = self._odds_key(slug, chunk)
            fresh = self.cache.get(key) is None
            try:
                payload = await self._call("odds-by-tournaments", {
                    "tournamentIds": ",".join(str(t) for t in chunk), "bookmaker": slug,
                    "language": "en", "verbosity": 3}, ttl=self.ttl)
            except DataUnavailable as exc:
                failures.append(exc)
                if exc.kind in ("credentials", "quota"):
                    break
                continue
            # A cached payload keeps the time it was really fetched, so its age stays honest.
            if fresh or key not in self.fetched_at:
                self.fetched_at[key] = datetime.now(timezone.utc)
            quotes.extend(parse_odds(payload, markets, participants, fetched_at=self.fetched_at[key]))
        if failures and not quotes:
            raise failures[0]
        return quotes

    def _batches(self, tournaments: list[int]):
        for slug in self.bookmakers:
            size = 3 if slug in EXCHANGES else 5
            for start in range(0, len(tournaments), size):
                yield slug, tournaments[start:start + size]

    def _odds_key(self, slug: str, chunk: list[int]):
        params = {"apiKey": self.api_key, "tournamentIds": ",".join(str(t) for t in chunk), "bookmaker": slug,
                  "language": "en", "verbosity": 3}
        return (f"{BASE}/odds-by-tournaments", tuple(sorted(params.items())), False)
