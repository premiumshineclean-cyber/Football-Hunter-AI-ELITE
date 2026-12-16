"""Optional live football score providers."""
from datetime import datetime, timezone

from football_hunter.data.providers import (
    Provider, FixtureData, RateLimiter, source_error,
)


def _dt(value):
    if not isinstance(value, str):
        raise ValueError("missing kickoff")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def _status(value, live_default=False):
    value = str(value or "").strip().upper()
    if value in {"1H", "2H", "ET", "P", "LIVE", "IN_PLAY", "INPLAY", "1ST HALF", "2ND HALF", "EXTRA TIME"}:
        return "IN_PLAY"
    if value in {"HT", "BREAK", "PAUSED", "HALF TIME", "HALF-TIME"}:
        return "PAUSED"
    if value in {"FT", "AET", "PEN", "FINISHED", "FULL TIME"}:
        return "FINISHED"
    if value in {"PST", "POSTPONED"}:
        return "POSTPONED"
    if value in {"CANC", "CANCELLED", "CANCELED"}:
        return "CANCELLED"
    if value in {"ABD", "ABANDONED"}:
        return "SUSPENDED"
    if value in {"NS", "TIMED", "SCHEDULED", "NOT STARTED"}:
        return "SCHEDULED"
    return "IN_PLAY" if live_default else "SCHEDULED"


class APIFootball(Provider):
    name = "API-Football"
    base_reliability = 0.82
    URL = "https://v3.football.api-sports.io/fixtures"

    def __init__(self, api_key, **kw):
        super().__init__(**kw)
        self.api_key = api_key.strip()
        self.limiter = RateLimiter(5)

    @property
    def configured(self):
        return bool(self.api_key)

    async def fixtures(self, date_from, date_to):
        # This adapter is intentionally live-only. Historical and scheduled
        # fixtures remain the responsibility of the existing providers.
        return []

    async def live_fixtures(self):
        if not self.configured:
            raise source_error(self.name, "not_configured")

        data = await self._get(
            self.URL,
            headers={"x-apisports-key": self.api_key},
            params={"live": "all"},
            ttl=60,
        )
        if not isinstance(data, dict) or not isinstance(data.get("response"), list):
            raise source_error(self.name, "unavailable")
        if data.get("errors"):
            raise source_error(self.name, "credentials_or_coverage")

        now = datetime.now(timezone.utc)
        out = []
        for row in data["response"]:
            try:
                fixture = row["fixture"]
                teams = row["teams"]
                league = row["league"]
                status_data = fixture["status"]
                home, away = teams["home"]["name"], teams["away"]["name"]
                if not home or not away:
                    continue
                out.append(FixtureData(
                    source=self.name,
                    external_id=str(fixture["id"]),
                    league_code=str(league.get("id") or "UNKNOWN"),
                    league_name=str(league.get("name") or "Unknown league"),
                    home=home.strip(),
                    away=away.strip(),
                    kickoff=_dt(fixture["date"]),
                    status=_status(status_data.get("short"), live_default=True),
                    home_goals=row.get("goals", {}).get("home"),
                    away_goals=row.get("goals", {}).get("away"),
                    fetched_at=now,
                ))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        return out


class Sportmonks(Provider):
    name = "Sportmonks"
    base_reliability = 0.82
    URL = "https://api.sportmonks.com/v3/football/livescores/inplay"

    def __init__(self, api_key, **kw):
        super().__init__(**kw)
        self.api_key = api_key.strip()
        self.limiter = RateLimiter(10)

    @property
    def configured(self):
        return bool(self.api_key)

    async def fixtures(self, date_from, date_to):
        # This adapter is intentionally live-only.
        return []

    async def live_fixtures(self):
        if not self.configured:
            raise source_error(self.name, "not_configured")

        data = await self._get(
            self.URL,
            headers={"Authorization": self.api_key},
            params={"include": "participants;scores;state;league"},
            ttl=60,
        )
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise source_error(self.name, "unavailable")

        now = datetime.now(timezone.utc)
        out = []
        for row in data["data"]:
            try:
                participants = row.get("participants") or []
                home = next(
                    p.get("name") for p in participants
                    if (p.get("meta") or {}).get("location") == "home"
                )
                away = next(
                    p.get("name") for p in participants
                    if (p.get("meta") or {}).get("location") == "away"
                )
                if not home or not away:
                    continue

                state = row.get("state") or {}
                state_name = state.get("name") or state.get("short_name")
                status = _status(state_name, live_default=True)

                scores = row.get("scores") or []
                home_goals = away_goals = None
                for item in scores:
                    score = item.get("score") or {}
                    goals = score.get("goals")
                    location = (item.get("description") or "").upper()
                    participant_id = item.get("participant_id")
                    participant = next(
                        (p for p in participants if p.get("id") == participant_id),
                        {},
                    )
                    side = (participant.get("meta") or {}).get("location")
                    if location in {"CURRENT", "2ND_HALF", "1ST_HALF"}:
                        if side == "home":
                            home_goals = goals
                        elif side == "away":
                            away_goals = goals

                league = row.get("league") or {}
                kickoff = row.get("starting_at")
                if not kickoff and row.get("starting_at_timestamp"):
                    kickoff = datetime.fromtimestamp(
                        row["starting_at_timestamp"], timezone.utc
                    ).isoformat()

                out.append(FixtureData(
                    source=self.name,
                    external_id=str(row["id"]),
                    league_code=str(league.get("id") or row.get("league_id") or "UNKNOWN"),
                    league_name=str(league.get("name") or "Unknown league"),
                    home=home.strip(),
                    away=away.strip(),
                    kickoff=_dt(kickoff),
                    status=status,
                    home_goals=home_goals,
                    away_goals=away_goals,
                    fetched_at=now,
                ))
            except (KeyError, TypeError, ValueError, StopIteration, AttributeError):
                continue
        return out
