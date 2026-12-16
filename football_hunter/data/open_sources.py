
"""Free open-data football providers.

Open-Matchday is for personal, non-commercial use only.
OpenFootball dates may not include a verified kickoff time.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any

from football_hunter.data.providers import Provider, FixtureData


def _dt(value: Any, default_noon: bool = False) -> datetime | None:
    if not value:
        return None
    try:
        text = str(value).strip().replace("Z", "+00:00")
        if len(text) == 10:
            if not default_noon:
                return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
            text += "T12:00:00+00:00"
        result = datetime.fromisoformat(text)
        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)
        return result.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    try:
        if value is None or str(value).strip() == "":
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _inside(kickoff: datetime, start: datetime, end: datetime) -> bool:
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return start <= kickoff <= end


class OpenSourcesProvider(Provider):
    """Base marker for public, keyless football data sources."""

    @property
    def configured(self) -> bool:
        return True


class ESPNProvider(OpenSourcesProvider):
    name = "ESPN"
    base_reliability = 0.78

    def __init__(self, leagues: str = "eng.1,esp.1,ger.1,ita.1,fra.1,ned.1,uefa.champions", **kwargs):
        super().__init__(**kwargs)
        self.leagues = [x.strip() for x in leagues.split(",") if x.strip()]

    async def fixtures(self, date_from: datetime, date_to: datetime) -> list[FixtureData]:
        output = []
        for league in self.leagues:
            url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/scoreboard"
            try:
                payload = await self._get(url, ttl=180)
                events = payload.get("events", []) if isinstance(payload, dict) else []
                for event in events:
                    comp = (event.get("competitions") or [{}])[0]
                    competitors = comp.get("competitors", [])
                    home: dict = next((x for x in competitors if x.get("homeAway") == "home"), {})
                    away: dict = next((x for x in competitors if x.get("homeAway") == "away"), {})
                    kickoff = _dt(event.get("date"))
                    if not kickoff or not home.get("team") or not away.get("team"):
                        continue
                    if not _inside(kickoff, date_from, date_to):
                        continue
                    status = ((event.get("status") or {}).get("type") or {}).get("name", "SCHEDULED")
                    output.append(FixtureData(
                        source=self.name,
                        external_id=str(event.get("id", "")),
                        league_code=league,
                        league_name=(payload.get("leagues") or [{}])[0].get("name", league),
                        home=home["team"].get("displayName", "Unknown"),
                        away=away["team"].get("displayName", "Unknown"),
                        kickoff=kickoff,
                        status=status,
                        home_goals=_int(home.get("score")),
                        away_goals=_int(away.get("score")),
                        fetched_at=datetime.now(timezone.utc),
                    ))
            except Exception:
                continue
        return output


class OpenFootballProvider(OpenSourcesProvider):
    name = "OpenFootball"
    base_reliability = 0.72

    def __init__(self, files: str = "", **kwargs):
        super().__init__(**kwargs)
        defaults = [
            "2026-27/en.1.json", "2026-27/es.1.json",
            "2026-27/de.1.json", "2026-27/it.1.json",
            "2026-27/fr.1.json", "2026-27/nl.1.json",
        ]
        self.files = [x.strip() for x in (files.split(",") if files else defaults) if x.strip()]

    async def fixtures(self, date_from: datetime, date_to: datetime) -> list[FixtureData]:
        output = []
        for path in self.files:
            url = "https://raw.githubusercontent.com/openfootball/football.json/master/" + path
            try:
                payload = await self._get(url, ttl=21600)
                rows = (
                    payload.get("matches", [])
                    if isinstance(payload, dict)
                    else payload if isinstance(payload, list) else []
                )
                for row in rows:
                    day = row.get("date")
                    clock = row.get("time")
                    kickoff = _dt(
                        f"{day}T{clock}:00+00:00" if day and clock else day,
                        default_noon=True,
                    )
                    if not kickoff or not _inside(kickoff, date_from, date_to):
                        continue
                    score = row.get("score") or {}
                    ft = score.get("ft") if isinstance(score, dict) else None
                    if not isinstance(ft, (list, tuple)):
                        ft = [None, None]
                    output.append(FixtureData(
                        source=self.name,
                        external_id=f"{path}:{row.get('date')}:{row.get('team1')}:{row.get('team2')}",
                        league_code=path.rsplit("/", 1)[-1].removesuffix(".json"),
                        league_name=path.rsplit("/", 1)[-1].removesuffix(".json"),
                        home=row.get("team1", "Unknown"),
                        away=row.get("team2", "Unknown"),
                        kickoff=kickoff,
                        status="FINISHED" if ft and ft[0] is not None and ft[1] is not None else "SCHEDULED",
                        home_goals=_int(ft[0]) if len(ft) > 0 else None,
                        away_goals=_int(ft[1]) if len(ft) > 1 else None,
                        fetched_at=datetime.now(timezone.utc),
                    ))
            except Exception:
                continue
        return output


class OpenMatchdayProvider(OpenSourcesProvider):
    name = "Open-Matchday"
    base_reliability = 0.75

    def __init__(self, leagues: str = "", **kwargs):
        super().__init__(**kwargs)
        self.leagues = [x.strip() for x in (leagues.split(",") if leagues else [
            "ENG_1_premier-league", "ESP_1_la-liga", "GER_1_bundesliga",
            "ITA_1_serie-a", "FRA_1_ligue-1", "NED_1_eredivisie",
        ]) if x.strip()]

    async def fixtures(self, date_from: datetime, date_to: datetime) -> list[FixtureData]:
        output = []
        for league in self.leagues:
            for season in ("2627",):
                for kind in ("fixtures", "results"):
                    url = (
                        "https://raw.githubusercontent.com/oladeeayo/open-matchday/"
                        f"master/data/{league}/{kind}_{season}.csv"
                    )
                    try:
                        raw = await self._get(url, ttl=21600, as_text=True)
                        if not isinstance(raw, str) or not raw.strip():
                            continue
                        for row in csv.DictReader(io.StringIO(raw)):
                            day = (row.get("date") or "").strip()
                            clock = (row.get("time") or "").strip()
                            # Dataset uses CET-1; convert its clock to UTC.
                            kickoff = _dt(f"{day}T{clock}:00+01:00") if clock else _dt(day, default_noon=True)
                            if not kickoff or not _inside(kickoff, date_from, date_to):
                                continue
                            hg, ag = _int(row.get("ft_home")), _int(row.get("ft_away"))
                            output.append(FixtureData(
                                source=self.name,
                                external_id=f"{league}:{season}:{day}:{row.get('home')}:{row.get('away')}",
                                league_code=league,
                                league_name=league,
                                home=row.get("home", "Unknown"),
                                away=row.get("away", "Unknown"),
                                kickoff=kickoff,
                                status="FINISHED" if hg is not None and ag is not None else "SCHEDULED",
                                home_goals=hg,
                                away_goals=ag,
                                fetched_at=datetime.now(timezone.utc),
                                home_shots=_int(row.get("home_shots")),
                                away_shots=_int(row.get("away_shots")),
                                home_shots_target=_int(row.get("home_target")),
                                away_shots_target=_int(row.get("away_target")),
                                home_corners=_int(row.get("home_corners")),
                                away_corners=_int(row.get("away_corners")),
                                home_yellows=_int(row.get("home_yellow")),
                                away_yellows=_int(row.get("away_yellow")),
                                home_reds=_int(row.get("home_red")),
                                away_reds=_int(row.get("away_red")),
                                home_fouls=_int(row.get("home_fouls")),
                                away_fouls=_int(row.get("away_fouls")),
                                home_half_goals=_int(row.get("ht_home")),
                                away_half_goals=_int(row.get("ht_away")),
                            ))
                    except Exception:
                        continue
        return output


class StatsBombProvider(OpenSourcesProvider):
    name = "StatsBomb Open Data"
    base_reliability = 0.82

    def __init__(self, max_competitions: int = 5, **kwargs):
        super().__init__(**kwargs)
        self.max_competitions = max(1, min(int(max_competitions), 20))

    async def events(self, match_id: str):
        url = (
            "https://raw.githubusercontent.com/statsbomb/open-data/master/"
            f"data/events/{match_id}.json"
        )
        return await self._get(url, ttl=86400)

    async def lineups(self, match_id: str):
        url = (
            "https://raw.githubusercontent.com/statsbomb/open-data/master/"
            f"data/lineups/{match_id}.json"
        )
        return await self._get(url, ttl=86400)

    async def fixtures(self, date_from: datetime, date_to: datetime) -> list[FixtureData]:
        url = "https://raw.githubusercontent.com/statsbomb/open-data/master/data/competitions.json"
        output = []
        try:
            competitions = await self._get(url, ttl=86400)
            for competition in (competitions or [])[:self.max_competitions]:
                cid = competition.get("competition_id")
                sid = competition.get("season_id")
                if cid is None or sid is None:
                    continue
                matches_url = (
                    "https://raw.githubusercontent.com/statsbomb/open-data/master/"
                    f"data/matches/{cid}/{sid}.json"
                )
                try:
                    matches = await self._get(matches_url, ttl=86400)
                except Exception:
                    continue
                for match in matches or []:
                    kickoff = _dt(match.get("match_date"), default_noon=True)
                    if not kickoff or not _inside(kickoff, date_from, date_to):
                        continue
                    home = (match.get("home_team") or {}).get("home_team_name")
                    away = (match.get("away_team") or {}).get("away_team_name")
                    if not home or not away:
                        continue
                    output.append(FixtureData(
                        source=self.name,
                        external_id=str(match.get("match_id")),
                        league_code=str(cid),
                        league_name=(competition.get("competition_name") or "StatsBomb"),
                        home=home,
                        away=away,
                        kickoff=kickoff,
                        status=match.get("match_status") or "FINISHED",
                        home_goals=_int(match.get("home_score")),
                        away_goals=_int(match.get("away_score")),
                        fetched_at=datetime.now(timezone.utc),
                    ))
        except Exception:
            return []
        return output
