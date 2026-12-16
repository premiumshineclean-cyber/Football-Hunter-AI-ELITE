"""PinnFeed soccer odds adapter. Football fixtures come from football-data.org."""
from datetime import datetime, timezone

from football_hunter.data.providers import OddsQuote, Provider, RateLimiter, source_error


def _dt(value):
    if not value:
        raise ValueError("missing event start time")
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _selection(name, home, away):
    value = str(name or "").strip().lower()
    if value in ("draw", "tie", "x"):
        return "draw"
    if value in ("home", "1") or value == str(home).strip().lower():
        return "home"
    if value in ("away", "2") or value == str(away).strip().lower():
        return "away"
    if value in ("over", "o"):
        return "over"
    if value in ("under", "u"):
        return "under"
    return None


class PinnFeedOdds(Provider):
    name = "PinnFeed"
    base_reliability = 0.78
    live_sharp = True  # polled often by the steam watcher
    URL = "https://pinnfeed.io/v1/odds"

    def __init__(self, api_key, **kw):
        super().__init__(**kw)
        self.api_key = api_key.strip()
        self.limiter = RateLimiter(60)

    @property
    def configured(self):
        return bool(self.api_key)

    async def fixtures(self, date_from, date_to):
        # PinnFeed is used only for odds; canonical fixtures come from football-data.org.
        return []

    async def odds(self):
        if not self.configured:
            raise source_error(self.name, "not_configured")
        data = await self._get(
            self.URL,
            headers={"x-api-key": self.api_key},
            params={"sport": "soccer", "market": "moneyline,total", "main": "true", "limit": 200},
            ttl=180,
        )
        if not isinstance(data, dict) or not isinstance(data.get("events"), list):
            raise source_error(self.name, "unavailable")
        stamp = datetime.now(timezone.utc)  # one snapshot time for every price of this response
        out = []
        for event in data["events"]:
            try:
                home, away = event["home"], event["away"]
                kickoff = _dt(event.get("startTime"))
                for market in event.get("markets", []):
                    kind, line = market.get("type"), market.get("line")
                    if kind == "moneyline":
                        label = "1X2"
                    elif kind == "total" and line is not None:
                        label = f"OU{float(line):g}"
                    else:
                        continue
                    for outcome in market.get("outcomes", []):
                        selection = _selection(outcome.get("name"), home, away)
                        price = float(outcome.get("decimal") or 0)
                        if selection and price > 1:
                            out.append(OddsQuote(home, away, kickoff, "PinnFeed", label, selection, price, stamp))
            except (KeyError, TypeError, ValueError):
                continue
        return out

    async def odds_for_sport(self, sport):
        # UCL workflow filters against canonical UCL fixtures after retrieving soccer odds.
        if sport != "soccer_uefa_champs_league":
            raise ValueError("Unsupported PinnFeed sport filter")
        return await self.odds()
