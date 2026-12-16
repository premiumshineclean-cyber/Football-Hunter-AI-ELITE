"""Permanent league monitor: team tendencies that are stronger than chance.

Any team will look "draw-heavy" over a short run, so a raw rate is worthless on its own.
Every pattern here is tested against the league's own base rate with an exact binomial
test, needs a minimum sample, and is reported with its p-value and the number of matches
behind it. Nothing is reported as a pattern unless it clears both gates, and even then it
is a tendency that held in the past, not a promise about the next match.

Multiplicity is real: scanning many teams across many patterns will throw up some low
p-values by chance alone, so the threshold is deliberately strict and the sample size is
always shown next to the claim.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from scipy.stats import binomtest
from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from football_hunter.db import models as D

MIN_MATCHES = 12  # below this a rate means nothing
ALPHA = 0.01  # strict, because many teams x many patterns are scanned at once
MIN_LIFT = 1.25  # the team's rate must also be materially above the league's, not just significant
RECENT_DAYS = 540


@dataclass
class TeamMatch:
    team: str
    league: str
    home: bool
    goals_for: int
    goals_against: int
    kickoff: datetime
    half_for: int | None = None  # goals scored by half time
    half_against: int | None = None

    @property
    def second_half_for(self) -> int | None:
        return None if self.half_for is None else self.goals_for - self.half_for

    @property
    def second_half_against(self) -> int | None:
        return None if self.half_against is None else self.goals_against - self.half_against

    @property
    def total(self) -> int:
        return self.goals_for + self.goals_against

    @property
    def drew(self) -> bool:
        return self.goals_for == self.goals_against

    @property
    def btts(self) -> bool:
        return self.goals_for > 0 and self.goals_against > 0

    @property
    def scoreline(self) -> tuple[int, int]:
        """Scoreline from this team's point of view."""
        return (self.goals_for, self.goals_against)


@dataclass
class Pattern:
    team: str
    league: str
    kind: str
    label: str
    hits: int
    matches: int
    rate: float
    base_rate: float
    p_value: float
    detail: str = ""

    @property
    def lift(self) -> float:
        return self.rate / self.base_rate if self.base_rate > 0 else float("inf")


# Each check: key -> (Arabic label, predicate over a TeamMatch)
CHECKS: dict[str, tuple[str, Callable[["TeamMatch"], bool]]] = {
    "draw": ("كثير التعادل", lambda m: m.drew),
    "btts": ("الفريقان يسجلان", lambda m: m.btts),
    "over25": ("أكثر من 2.5 هدف", lambda m: m.total > 2),
    "under25": ("أقل من 2.5 هدف", lambda m: m.total < 3),
    "clean_sheet": ("يحافظ على شباكه نظيفة", lambda m: m.goals_against == 0),
    "fails_to_score": ("يعجز عن التسجيل", lambda m: m.goals_for == 0),
}

# Half-time checks, skipped for a match whose half-time score was not stored.
HALF_CHECKS: dict[str, tuple[str, Callable[["TeamMatch"], bool | None]]] = {
    "scores_second_half": ("يسجل في الشوط الثاني", lambda m: None if m.second_half_for is None
                           else m.second_half_for > 0),
    "concedes_second_half": ("يستقبل في الشوط الثاني", lambda m: None if m.second_half_against is None
                             else m.second_half_against > 0),
    "scores_first_half": ("يسجل في الشوط الأول", lambda m: None if m.half_for is None else m.half_for > 0),
    "leads_at_half": ("متقدم عند الاستراحة", lambda m: None if m.half_for is None or m.half_against is None
                      else m.half_for > m.half_against),
    "goalless_first_half": ("شوط أول بلا أهداف", lambda m: None if m.half_for is None or m.half_against is None
                            else m.half_for == 0 and m.half_against == 0),
}


def team_matches(s: Session, since: datetime | None = None) -> list[TeamMatch]:
    """Every stored finished match, once per real match, as two team-side rows."""
    home, away = aliased(D.Team), aliased(D.Team)
    q = (select(home.name, away.name, D.Fixture.home_goals, D.Fixture.away_goals, D.Fixture.kickoff,
                D.League.name, D.Fixture.home_team_id, D.Fixture.away_team_id,
                D.Fixture.home_half_goals, D.Fixture.away_half_goals)
         .join(home, home.id == D.Fixture.home_team_id).join(away, away.id == D.Fixture.away_team_id)
         .outerjoin(D.League, D.League.id == D.Fixture.league_id)
         .where(D.Fixture.status == "FINISHED", D.Fixture.home_goals.is_not(None),
                D.Fixture.away_goals.is_not(None)))
    if since is not None:
        q = q.where(D.Fixture.kickoff >= since)
    seen: set[tuple] = set()
    out: list[TeamMatch] = []
    for hname, aname, hg, ag, kickoff, league, hid, aid, hh, ah in s.execute(q.order_by(D.Fixture.kickoff)):
        kickoff = kickoff if kickoff.tzinfo else kickoff.replace(tzinfo=timezone.utc)
        key = (hid, aid, kickoff.date())
        if key in seen:
            continue
        seen.add(key)
        name = league or "—"
        # A half-time score above the final score is a corrupt row, so the half is dropped.
        if hh is None or ah is None or hh > hg or ah > ag:
            hh = ah = None
        out.append(TeamMatch(hname, name, True, hg, ag, kickoff, hh, ah))
        out.append(TeamMatch(aname, name, False, ag, hg, kickoff, ah, hh))
    return out


def _significant(hits: int, matches: int, base_rate: float) -> float | None:
    """One-sided exact binomial p-value when the team is above the base rate, else None."""
    if matches < MIN_MATCHES or base_rate <= 0 or base_rate >= 1:
        return None
    if hits / matches <= base_rate:
        return None
    return float(binomtest(hits, matches, base_rate, alternative="greater").pvalue)


def scan(s: Session, since: datetime | None = None, league: str | None = None,
         alpha: float = ALPHA, min_matches: int = MIN_MATCHES) -> list[Pattern]:
    """Team tendencies that beat their own league's base rate by a significant margin."""
    now = datetime.now(timezone.utc)
    rows = team_matches(s, since if since is not None else now - timedelta(days=RECENT_DAYS))
    if league:
        rows = [m for m in rows if m.league == league]
    by_league: dict[str, list[TeamMatch]] = {}
    for m in rows:
        by_league.setdefault(m.league, []).append(m)
    found: list[Pattern] = []
    for league_name, matches in by_league.items():
        if len(matches) < min_matches * 4:
            continue
        base = {key: sum(1 for m in matches if test(m)) / len(matches) for key, (_, test) in CHECKS.items()}
        # Half-time checks use only the matches whose half-time score is known.
        half_rows = [m for m in matches if m.half_for is not None]
        half_base = ({key: sum(1 for m in half_rows if half_test(m)) / len(half_rows)
                      for key, (_, half_test) in HALF_CHECKS.items()}
                     if len(half_rows) >= min_matches * 4 else {})
        by_team: dict[str, list[TeamMatch]] = {}
        for m in matches:
            by_team.setdefault(m.team, []).append(m)
        for team, team_rows in by_team.items():
            n = len(team_rows)
            if n < min_matches:
                continue
            for key, (label, test) in CHECKS.items():
                hits = sum(1 for m in team_rows if test(m))
                rate, base_rate = hits / n, base[key]
                p = _significant(hits, n, base_rate)
                if p is None or p > alpha or (base_rate > 0 and rate / base_rate < MIN_LIFT):
                    continue
                found.append(Pattern(team, league_name, key, label, hits, n, rate, base_rate, p))
            team_halves = [m for m in team_rows if m.half_for is not None]
            if half_base and len(team_halves) >= min_matches:
                hn = len(team_halves)
                for key, (label, half_test) in HALF_CHECKS.items():
                    # Every row here has a half-time score, so the check never returns None.
                    hits = sum(1 for m in team_halves if half_test(m))
                    rate, base_rate = hits / hn, half_base[key]
                    p = _significant(hits, hn, base_rate)
                    if p is None or p > alpha or (base_rate > 0 and rate / base_rate < MIN_LIFT):
                        continue
                    found.append(Pattern(team, league_name, key, label, hits, hn, rate, base_rate, p))
            # A repeated exact scoreline, tested against how often that score occurs in the league.
            counts: dict[tuple[int, int], int] = {}
            for m in team_rows:
                counts[m.scoreline] = counts.get(m.scoreline, 0) + 1
            score, hits = max(counts.items(), key=lambda kv: kv[1])
            league_hits = sum(1 for m in matches if m.scoreline == score)
            base_rate = league_hits / len(matches)
            p = _significant(hits, n, base_rate)
            if p is not None and p <= alpha and hits >= 4 and (base_rate <= 0 or hits / n / base_rate >= MIN_LIFT):
                found.append(Pattern(team, league_name, "scoreline", "نتيجة متكررة", hits, n, hits / n, base_rate, p,
                                     detail=f"{score[0]}-{score[1]}"))
    return sorted(found, key=lambda x: (x.p_value, -x.lift))


def summarise(patterns: list[Pattern], limit: int = 12) -> list[Pattern]:
    """Strongest patterns, at most one per team so one streaky side cannot fill the list."""
    seen: set[str] = set()
    out = []
    for p in patterns:
        if p.team in seen:
            continue
        seen.add(p.team)
        out.append(p)
        if len(out) >= limit:
            break
    return out
