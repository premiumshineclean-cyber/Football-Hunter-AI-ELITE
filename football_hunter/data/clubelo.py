"""ClubElo adapter (free, no key): an independent rating model for European clubs.

ClubElo publishes current Elo ratings and outcome probabilities for upcoming
fixtures. It is a separate model family from our score model and from bookmaker
prices, so when it agrees with them a selection is more trustworthy.

Parsing is tolerant: outcome probabilities are summed from goal-difference columns
(``GD=1``, ``GD>5``, ...) and, when exact-score columns (``R:2-1``) exist, totals and
BTTS probabilities are derived from them. Unknown layouts are rejected, not guessed.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone

from football_hunter.data.providers import DATA_USER_AGENT, Provider, RateLimiter, source_error

BASE = "http://api.clubelo.com"
_GD = re.compile(r"^GD\s*(<|=|>)\s*(-?\d+)$")
_SCORE = re.compile(r"^R:(\d+)-(\d+)$")


@dataclass
class EloFixture:
    day: date
    country: str
    home: str
    away: str
    probabilities: dict[tuple[str, str], float] = field(default_factory=dict)

    @property
    def kickoff(self) -> datetime:
        return datetime.combine(self.day, time(15, 0), timezone.utc)


@dataclass
class EloRating:
    club: str
    country: str
    level: int | None
    elo: float
    rank: int | None


def _rows(text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items() if k} for row in reader]


def _float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_fixtures(text: str) -> list[EloFixture]:
    out = []
    for row in _rows(text):
        home, away = row.get("Home", ""), row.get("Away", "")
        try:
            day = datetime.strptime(row.get("Date", ""), "%Y-%m-%d").date()
        except ValueError:
            continue
        if not home or not away:
            continue
        home_p = draw_p = away_p = 0.0
        seen_gd = False
        scores: dict[tuple[int, int], float] = {}
        for column, value in row.items():
            number = _float(value)
            if number is None:
                continue
            if match := _GD.match(column):
                seen_gd = True
                op, n = match.group(1), int(match.group(2))
                if op == "=" and n == 0:
                    draw_p += number
                elif (op == "=" and n > 0) or (op == ">" and n >= 0):
                    home_p += number
                else:
                    away_p += number
            elif match := _SCORE.match(column):
                scores[(int(match.group(1)), int(match.group(2)))] = number
        if not seen_gd and scores:
            home_p = sum(p for (h, a), p in scores.items() if h > a)
            draw_p = sum(p for (h, a), p in scores.items() if h == a)
            away_p = sum(p for (h, a), p in scores.items() if h < a)
        total = home_p + draw_p + away_p
        if total < 0.9 or total > 1.1:
            continue
        probs = {("1X2", "home"): home_p / total, ("1X2", "draw"): draw_p / total, ("1X2", "away"): away_p / total,
                 ("DC", "1X"): (home_p + draw_p) / total, ("DC", "X2"): (draw_p + away_p) / total,
                 ("DC", "12"): (home_p + away_p) / total}
        score_total = sum(scores.values())
        if scores and 0.85 <= score_total <= 1.1:
            for line in (0.5, 1.5, 2.5, 3.5):
                over = sum(p for (h, a), p in scores.items() if h + a > line) / score_total
                probs[(f"OU{line}", "over")] = over
                probs[(f"OU{line}", "under")] = 1 - over
            btts = sum(p for (h, a), p in scores.items() if h > 0 and a > 0) / score_total
            probs[("BTTS", "yes")], probs[("BTTS", "no")] = btts, 1 - btts
        out.append(EloFixture(day, row.get("Country", ""), home, away, probs))
    return out


def parse_ratings(text: str) -> list[EloRating]:
    out = []
    for row in _rows(text):
        elo = _float(row.get("Elo"))
        if elo is None or not row.get("Club"):
            continue
        level, rank = _float(row.get("Level")), _float(row.get("Rank"))
        out.append(EloRating(row["Club"], row.get("Country", ""), int(level) if level else None, elo,
                             int(rank) if rank else None))
    return sorted(out, key=lambda r: r.elo, reverse=True)


class ClubElo(Provider):
    name = "ClubElo"
    base_reliability = 0.8
    follow_redirects = True
    user_agent = DATA_USER_AGENT

    def __init__(self, enabled: bool = True, **kw):
        super().__init__(**kw)
        self.enabled = enabled
        self.limiter = RateLimiter(20)

    @property
    def configured(self) -> bool:
        return self.enabled

    async def fixtures(self, date_from, date_to):
        return []  # probabilities only; canonical fixtures come from fixture providers

    async def elo_fixtures(self) -> list[EloFixture]:
        if not self.configured:
            raise source_error(self.name, "not_configured")
        text = await self._get(f"{BASE}/Fixtures", ttl=6 * 3600, as_text=True)
        parsed = parse_fixtures(text if isinstance(text, str) else "")
        if text and not parsed and "Home" not in str(text)[:200]:
            raise source_error(self.name, "unavailable")
        return parsed

    async def ratings(self, day: date | None = None) -> list[EloRating]:
        if not self.configured:
            raise source_error(self.name, "not_configured")
        day = day or datetime.now(timezone.utc).date()
        text = await self._get(f"{BASE}/{day.isoformat()}", ttl=12 * 3600, as_text=True)
        parsed = parse_ratings(text if isinstance(text, str) else "")
        if not parsed:
            raise source_error(self.name, "unavailable")
        return parsed
