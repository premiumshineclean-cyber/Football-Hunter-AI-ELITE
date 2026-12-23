"""Application services: sync data, predict, store odds, build tickets, bankroll."""
import logging
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from football_hunter import MODEL_VERSION
from football_hunter.analytics import fusion as F
from football_hunter.analytics import market as MK
from football_hunter.analytics import models as M
from football_hunter.analytics import match_stats as MS
from football_hunter.analytics import opportunity as O
from football_hunter.analytics import tickets as T
from football_hunter.analytics.odds import fair_probabilities_by_bookmaker
from football_hunter.data.providers import DataUnavailable, FixtureData, age_hours
from football_hunter.data.teams import canonical_key, match_all, team_similarity
from football_hunter.config import get_settings
from football_hunter.db import models as D

log = logging.getLogger("football_hunter.service")
CLOSING_SOURCE = "football-data.co.uk:closing"
UNMATCHED_SAMPLE = 12  # names kept per sync so a discarded price can be diagnosed
SHOT_FIELDS = ("home_shots", "away_shots", "home_shots_target", "away_shots_target",
               "home_corners", "away_corners", "home_yellows", "away_yellows",
               "home_reds", "away_reds", "home_fouls", "away_fouls",
               "home_half_goals", "away_half_goals")
ELO_SOURCE = "ClubElo"
MARKET_LABELS = {"1X2": {"home": "1", "draw": "X", "away": "2"}}
AMSTERDAM = ZoneInfo("Europe/Amsterdam")
LIVE_STATUSES = ("IN_PLAY", "PAUSED", "LIVE")


def amsterdam_day_bounds(now: datetime, offset: int = 0) -> tuple[datetime, datetime]:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    day = now.astimezone(AMSTERDAM).date() + timedelta(days=offset)
    start = datetime.combine(day, datetime.min.time(), AMSTERDAM)
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), AMSTERDAM)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def normalize(name: str) -> str:
    if not isinstance(name, str):
        return ""
    return re.sub(r"\s+", " ", re.sub(r"\b(fc|cf|afc|sc)\b|[.\-']", " ", name.lower())).strip()


def get_user(s: Session, discord_id: int, default_lang: str = "ar") -> D.User:
    u = s.scalar(select(D.User).where(D.User.discord_id == discord_id))
    if not u:
        u = D.User(discord_id=discord_id, language=default_lang)
        s.add(u)
        s.flush()
    return u


def _team(s: Session, name: str) -> D.Team:
    """Resolve a provider team name to one Team row using cross-source identity."""
    cache = s.info.get("team_by_key")
    if cache is None:
        cache = {}
        for team in s.scalars(select(D.Team).order_by(D.Team.id)):
            cache.setdefault(canonical_key(team.name), team)
        s.info["team_by_key"] = cache
    key = canonical_key(name)
    t = cache.get(key)
    if t is None:
        n = normalize(name)
        t = s.scalar(select(D.Team).where(D.Team.normalized_name == n))
        if not t:
            t = D.Team(name=name, normalized_name=n)
            s.add(t)
            s.flush()
        cache[key] = t
    return t


def _league(s: Session, code: str, name: str) -> D.League:
    cache = s.info.setdefault("league_by_code", {})
    lg = cache.get(code)
    if lg is None:
        lg = s.scalar(select(D.League).where(D.League.code == code))
        if not lg:
            lg = D.League(code=code, name=name)
            s.add(lg)
            s.flush()
        cache[code] = lg
    return lg


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def upsert_fixtures(s: Session, items: list[FixtureData]) -> int:
    # Validate team names before grouping duplicate provider records.
    valid = []
    for f in items:
        if (not isinstance(f.home, str) or not f.home.strip()
                or not isinstance(f.away, str) or not f.away.strip()):
            log.warning("skipping fixture with missing team name from %s", getattr(f, "source", "unknown"))
            continue
        valid.append(f)

    # Collapse identical records. If one provider returns conflicting records
    # for the same external identity in a single batch, reject that identity.
    grouped: dict[tuple[str, str], list[FixtureData]] = {}
    for f in valid:
        grouped.setdefault((f.source, str(f.external_id)), []).append(f)

    deduplicated = []
    for key, rows in grouped.items():
        if len(rows) == 1:
            deduplicated.append(rows[0])
            continue

        signatures = {
            tuple(sorted((name, repr(value)) for name, value in vars(row).items()
                         if name != "fetched_at"))
            for row in rows
        }
        if len(signatures) != 1:
            log.warning(
                "rejecting %s conflicting duplicate fixture records for %s/%s",
                len(rows), key[0], key[1],
            )
            continue

        # Identical fixture data: retain the most recently fetched copy.
        deduplicated.append(max(rows, key=lambda row: _utc(row.fetched_at)))

    count = 0
    existing: dict[tuple[str, str], D.Fixture] = {}
    by_source: dict[str, list[str]] = {}
    for f in deduplicated:
        by_source.setdefault(f.source, []).append(str(f.external_id))

    for source, ids in by_source.items():
        unique = sorted(set(ids))
        for start in range(0, len(unique), 500):
            chunk = unique[start:start + 500]
            for fx in s.scalars(select(D.Fixture).where(
                D.Fixture.source == source,
                D.Fixture.external_id.in_(chunk),
            )):
                existing[(fx.source, fx.external_id)] = fx

    for f in deduplicated:
        kickoff, fetched_at = _utc(f.kickoff), _utc(f.fetched_at)
        lg = _league(s, f.league_code, f.league_name)
        key = (f.source, str(f.external_id))
        fx = existing.get(key)

        if not fx:
            fx = D.Fixture(
                source=f.source,
                external_id=str(f.external_id),
                home_team_id=_team(s, f.home).id,
                away_team_id=_team(s, f.away).id,
                kickoff=kickoff,
                league_id=lg.id,
            )
            s.add(fx)
            existing[key] = fx

        fx.status, fx.home_goals, fx.away_goals = (
            f.status, f.home_goals, f.away_goals
        )
        for stat in SHOT_FIELDS:
            value = getattr(f, stat, None)
            if value is not None:
                setattr(fx, stat, value)

        fx.kickoff, fx.fetched_at, fx.league_id = kickoff, fetched_at, lg.id
        count += 1

    s.flush()
    return count


def record_source(
    s: Session,
    name: str,
    ok: bool,
    reliability: float,
    error: str | None = None,
    fixture_count: int | None = None,
):
    """Persist an attempt separately from its outcome and returned fixture count."""
    now = datetime.now(timezone.utc)
    ds = s.scalar(select(D.DataSource).where(D.DataSource.name == name))
    if ds is None:
        ds = D.DataSource(name=name, successes=0, failures=0)
        s.add(ds)

    ds.reliability = reliability
    ds.last_attempt_at = now
    if fixture_count is not None:
        ds.last_fixture_count = max(0, int(fixture_count))

    if ok:
        ds.successes = (ds.successes or 0) + 1
        ds.last_success_at = now
        ds.last_error = None
        ds.last_status = (
            "success_empty"
            if fixture_count == 0
            else "success"
        )
    else:
        ds.failures = (ds.failures or 0) + 1
        ds.last_error = error
        ds.last_status = "failure"


async def sync_fixtures(s: Session, providers, days_back: int = 60, days_ahead: int = 3) -> list[str]:
    """Pull results+fixtures. Returns list of error messages for failed sources."""
    errors = []
    now = datetime.now(timezone.utc)
    # Current fixtures must not depend on older history being available.
    current_errors, _ = await sync_fixture_window(s, providers, now - timedelta(days=1),
                                                  now + timedelta(days=days_ahead))
    errors.extend(current_errors)
    for p in providers:
        end = now - timedelta(days=1)
        first = now - timedelta(days=days_back)
        while end > first:
            start = max(first, end - timedelta(days=9))
            window_errors, _ = await sync_fixture_window(s, [p], start, end)
            errors.extend(window_errors)
            if window_errors:
                break
            end = start
    return errors


async def sync_fixture_window(s: Session, providers, start: datetime, end: datetime,
                              live: bool = False) -> tuple[list[str], set[tuple[str, str]]]:
    """Fetch and save each source independently; failed sources do not hide successful ones."""
    errors = []
    retrieved = set()
    for p in providers:
        try:
            # Isolate each provider's database writes. A failed provider must
            # not leave the session in a broken transaction state.
            with s.begin_nested():
                if live:
                    if not hasattr(p, "live_fixtures"):
                        continue
                    items = await p.live_fixtures()
                else:
                    items = await p.fixtures(start, end)

                valid_items = [
                    item for item in items
                    if isinstance(item.home, str) and item.home.strip()
                    and isinstance(item.away, str) and item.away.strip()
                ]
                invalid_count = len(items) - len(valid_items)
                if invalid_count:
                    message = (
                        f"{p.name}: skipped {invalid_count} malformed fixture(s) "
                        "with missing team names"
                    )
                    errors.append(message)
                    log.warning(message)
                if items and not valid_items:
                    record_source(
                        s, p.name, False, p.reliability,
                        "malformed fixture records"
                    )
                    continue

                upsert_fixtures(s, valid_items)
                retrieved.update(
                    (item.source, item.external_id) for item in valid_items
                )
                record_source(
                    s, p.name, True, p.reliability,
                    fixture_count=len(valid_items),
                )

        except DataUnavailable as exc:
            message = str(exc)
            errors.append(message)
            log.warning("Provider %s unavailable: %s", p.name, message)
            record_source(
                s, p.name, False, p.reliability, message,
                fixture_count=0,
            )

        except Exception as exc:
            # Do not log arbitrary exception text: it may contain sensitive
            # request details. Keep the provider name and exception type.
            message = (
                f"{p.name}: unexpected provider error "
                f"({type(exc).__name__})"
            )
            errors.append(message)
            log.exception(
                "Unexpected error from provider %s (%s)",
                p.name, type(exc).__name__
            )
            record_source(
                s, p.name, False, p.reliability, message,
                fixture_count=0,
            )
    return errors, retrieved


def dedupe_quotes(quotes: list) -> list:
    """One quote per fixture/bookmaker/market/selection within a batch.

    A feed can list the same bookmaker twice (e.g. two columns mapped to one name, or two
    market IDs with the same meaning). Storing both made the price flip on every sync, which
    created fake line movement. The most recent quote wins; on a tie the first one is kept.
    """
    chosen: dict[tuple, object] = {}
    for q in quotes:
        key = (q.home, q.away, _utc(q.kickoff), getattr(q, "tournament_id", None), q.bookmaker, q.market, q.selection)
        current = chosen.get(key)
        stamp = getattr(q, "captured_at", None)
        if current is None:
            chosen[key] = q
            continue
        current_stamp = getattr(current, "captured_at", None)
        if stamp is not None and (current_stamp is None or _utc(stamp) > _utc(current_stamp)):
            chosen[key] = q
    return list(chosen.values())


def _odds_tournament_matches(provider, tournament_id, fixture) -> bool:
    """Match OddsPapi tournaments only to explicitly trusted league codes."""
    if tournament_id is None:
        return True

    mapping = getattr(provider, "tournament_keys", {}) or {}
    slug = mapping.get(int(tournament_id))
    league = fixture.league

    if not slug or league is None:
        return False

    trusted_codes = {
        "england/premier-league": {"E0", "FDUK-E0", "PL"},
        "spain/laliga": {"SP1", "FDUK-SP1", "PD"},
        "germany/bundesliga": {"D1", "FDUK-D1", "BL1"},
        "italy/serie-a": {"I1", "FDUK-I1", "SA"},
        "france/ligue-1": {"F1", "FDUK-F1", "FL1"},
        "england/championship": {"E1", "FDUK-E1"},
        "netherlands/eredivisie": {"N1", "FDUK-N1"},
        "portugal/liga-portugal": {"P1", "FDUK-P1"},
        "spain/laliga-2": {"SP2", "FDUK-SP2"},
        "italy/serie-b": {"I2", "FDUK-I2"},
        "france/ligue-2": {"F2", "FDUK-F2"},
    }

    allowed = trusted_codes.get(str(slug).strip().lower())
    code = str(getattr(league, "code", "") or "").strip().upper()

    return bool(allowed and code in allowed)


async def sync_odds(s: Session, provider) -> tuple[int, list[str]]:
    """Store quotes for known upcoming fixtures, matched by cross-source team identity and kickoff.

    A quote is attached to every stored record of the same fixture (several sources may
    hold it). Ambiguous name matches are skipped instead of guessed.
    """
    try:
        quotes = await provider.odds()
    except DataUnavailable as e:
        record_source(s, provider.name, False, provider.reliability, str(e))
        return 0, [str(e)]
    now = datetime.now(timezone.utc)
    horizon = get_settings().fixture_window_days
    fixtures = [fx for fx in fixtures_between(s, now - timedelta(hours=6), now + timedelta(days=horizon))
                if fx.status not in ("FINISHED", "CANCELLED", "POSTPONED")]
    prefetch_latest_odds(s, [fx.id for fx in fixtures])
    exact: dict[tuple[str, str], list[D.Fixture]] = {}
    candidates = []
    for fx in fixtures:
        exact.setdefault((canonical_key(fx.home_team.name), canonical_key(fx.away_team.name)), []).append(fx)
        candidates.append((fx.home_team.name, fx.away_team.name, _utc(fx.kickoff), fx))
    events: dict[tuple[str, str, datetime, int | None], list] = {}
    for q in dedupe_quotes(quotes):
        tournament_id = getattr(q, "tournament_id", None)
        events.setdefault((q.home, q.away, _utc(q.kickoff), tournament_id), []).append(q)
    n = unmatched = 0
    # A discarded event is a price we will never have, so keep a small sample of the names:
    # without it nobody can tell an out-of-scope competition from a team we simply spell
    # differently, and the aliases can never be fixed with evidence.
    unmatched_names: list[str] = []
    for (home, away, kickoff, tournament_id), event_quotes in events.items():
        eligible = [
            row for row in candidates
            if _odds_tournament_matches(provider, tournament_id, row[3])
        ]
        exact_rows = {
            (canonical_key(row[3].home_team.name), canonical_key(row[3].away_team.name))
            for row in eligible
        }
        matched = [
            fx for fx in exact.get((canonical_key(home), canonical_key(away)), [])
            if (canonical_key(fx.home_team.name), canonical_key(fx.away_team.name)) in exact_rows
            and _odds_tournament_matches(provider, tournament_id, fx)
            and abs((_utc(fx.kickoff) - kickoff).total_seconds()) < 12 * 3600
        ]
        if not matched:
            matched = match_all(home, away, kickoff, eligible)
        if not matched:
            unmatched += 1
            if len(unmatched_names) < UNMATCHED_SAMPLE:
                unmatched_names.append(f"{home} × {away} ({_utc(kickoff):%d/%m %H:%M})")
            continue
        for fx in matched:
            for q in event_quotes:
                if add_odds(s, fx.id, q.market, q.selection, q.odds, bookmaker=q.bookmaker, source=provider.name,
                            captured_at=getattr(q, "captured_at", None)):
                    n += 1
    provider.last_unmatched = unmatched
    provider.last_unmatched_names = unmatched_names
    record_source(s, provider.name, True, provider.reliability)
    return n, []


def fixtures_between(s: Session, start: datetime, end: datetime) -> list[D.Fixture]:
    return list(s.scalars(select(D.Fixture).where(D.Fixture.kickoff >= start, D.Fixture.kickoff < end)
                          .order_by(D.Fixture.kickoff)))


def _fixture_row_groups(rows):
    """Group provider copies only when league, teams, UTC date and kickoff agree."""
    buckets = {}
    for row in sorted(rows, key=lambda r: (r[0], r[1], r[2], _utc(r[5]))):
        league_id, home_id, away_id = row[0], row[1], row[2]
        kickoff = _utc(row[5])
        key = (league_id, home_id, away_id, kickoff.date())
        groups = buckets.setdefault(key, [])
        group = next(
            (g for g in groups if abs(_utc(g[0][5]) - kickoff) <= timedelta(hours=3)),
            None,
        )
        if group is None:
            group = []
            groups.append(group)
        group.append(row)
    return [group for groups in buckets.values() for group in groups]


def _consistent_columns(rows, start, count):
    """Merge complementary values; return None for any conflicting column."""
    merged = []
    for index in range(start, start + count):
        values = {row[index] for row in rows if row[index] is not None}
        if len(values) > 1:
            return None
        merged.append(next(iter(values)) if values else None)
    return tuple(merged)




def _statsbomb_name_matches(left: str, right: str) -> bool:
    """Conservative cross-provider team-name matching."""
    a = re.sub(r"[^a-z0-9]", "", normalize(left))
    b = re.sub(r"[^a-z0-9]", "", normalize(right))
    if not a or not b:
        return False
    if a == b:
        return True
    shorter, longer = sorted((a, b), key=len)
    return len(shorter) >= 7 and shorter in longer


def _statsbomb_shot_candidates(s: Session, as_of: datetime | None = None):
    """Complete historical StatsBomb shots-on-target, independent of league IDs."""
    sb_home, sb_away = aliased(D.Team), aliased(D.Team)

    q = (
        select(
            D.Fixture.id,
            D.Fixture.home_team_id,
            D.Fixture.away_team_id,
            sb_home.name,
            sb_away.name,
            D.Fixture.kickoff,
            D.Fixture.fetched_at,
            D.MatchStatistic.team_id,
            D.MatchStatistic.stats,
            D.MatchStatistic.fetched_at,
        )
        .join(D.MatchStatistic, D.MatchStatistic.fixture_id == D.Fixture.id)
        .join(sb_home, sb_home.id == D.Fixture.home_team_id)
        .join(sb_away, sb_away.id == D.Fixture.away_team_id)
        .where(
            D.Fixture.source == "StatsBomb Open Data",
            D.MatchStatistic.source == "StatsBomb Open Data",
            D.Fixture.status == "FINISHED",
            D.Fixture.home_goals.is_not(None),
            D.Fixture.away_goals.is_not(None),
        )
    )

    if as_of is not None:
        q = q.where(
            D.Fixture.kickoff < as_of,
            D.Fixture.fetched_at <= as_of,
            D.MatchStatistic.fetched_at <= as_of,
        )

    grouped = {}
    for row in s.execute(q):
        (
            fixture_id, home_id, away_id, home_name, away_name,
            kickoff, fixture_fetched, team_id, stats, stats_fetched,
        ) = row

        if not isinstance(stats, dict):
            continue

        event_count = stats.get("event_count")
        shots = stats.get("shots_on_target")
        if (
            isinstance(event_count, bool)
            or not isinstance(event_count, (int, float))
            or event_count <= 0
            or isinstance(shots, bool)
            or not isinstance(shots, (int, float))
            or shots < 0
            or int(shots) != shots
        ):
            continue

        record = grouped.setdefault(fixture_id, {
            "home_id": home_id,
            "away_id": away_id,
            "home_name": home_name,
            "away_name": away_name,
            "kickoff": _utc(kickoff),
            "home_values": set(),
            "away_values": set(),
            "available_at": max(_utc(fixture_fetched), _utc(stats_fetched)),
        })
        available_at = max(_utc(fixture_fetched), _utc(stats_fetched))
        record["available_at"] = max(record["available_at"], available_at)

        if team_id == home_id:
            record["home_values"].add(int(shots))
        elif team_id == away_id:
            record["away_values"].add(int(shots))

    candidates = []
    for record in grouped.values():
        home_values = record["home_values"]
        away_values = record["away_values"]
        if len(home_values) != 1 or len(away_values) != 1:
            continue

        candidates.append((
            record["home_name"],
            record["away_name"],
            record["kickoff"],
            next(iter(home_values)),
            next(iter(away_values)),
            record["available_at"],
        ))

    return candidates


def _statsbomb_shots_for_group(group, candidates):
    """Match both teams in home/away order and require a close kickoff."""
    target = group[0]
    target_home, target_away = target[3], target[4]
    target_kickoff = _utc(target[5])

    matches = []
    for home_name, away_name, kickoff, hst, ast, available_at in candidates:
        if not _statsbomb_name_matches(target_home, home_name):
            continue
        if not _statsbomb_name_matches(target_away, away_name):
            continue

        delta = abs((_utc(kickoff) - target_kickoff).total_seconds())
        if delta <= 18 * 3600:
            matches.append((delta, hst, ast, available_at))

    if not matches:
        return None

    nearest = min(item[0] for item in matches)
    nearest_matches = [item for item in matches if item[0] == nearest]
    values = {(hst, ast) for _, hst, ast, _ in nearest_matches}
    if len(values) != 1:
        return None
    available_at = max(item[3] for item in nearest_matches)
    hst, ast = next(iter(values))
    return hst, ast, available_at
def finished_matches(s: Session, league_id: int | None = None,
                     as_of: datetime | None = None,
                     strict_fetch_as_of: bool = False) -> list[M.Result]:
    """Finished matches merged across sources; conflicting scores are excluded."""
    home, away = aliased(D.Team), aliased(D.Team)
    q = (
        select(
            D.Fixture.league_id, D.Fixture.home_team_id, D.Fixture.away_team_id,
            home.name, away.name, D.Fixture.kickoff,
            D.Fixture.home_goals, D.Fixture.away_goals,
            D.Fixture.home_shots_target, D.Fixture.away_shots_target,
            D.Fixture.fetched_at,
        )
        .join(home, home.id == D.Fixture.home_team_id)
        .join(away, away.id == D.Fixture.away_team_id)
        .where(
            D.Fixture.status == "FINISHED",
            D.Fixture.home_goals.is_not(None),
            D.Fixture.away_goals.is_not(None),
        )
    )
    if league_id:
        q = q.where(D.Fixture.league_id == league_id)
    if as_of is not None:
        # Historical backfills may be imported long after the match.
        q = q.where(D.Fixture.kickoff < as_of)
        if strict_fetch_as_of:
            q = q.where(D.Fixture.fetched_at <= as_of)

    out = []
    statsbomb_candidates = _statsbomb_shot_candidates(s, as_of)
    for group in _fixture_row_groups(list(s.execute(q))):
        scores = {(r[6], r[7]) for r in group}
        if len(scores) != 1:
            log.warning("excluding conflicting final scores for %s vs %s", group[0][3], group[0][4])
            continue

        shots = _consistent_columns(group, 8, 2)
        if shots is None:
            hst, ast = None, None
        else:
            hst, ast = shots

        first = group[0]
        hg, ag = next(iter(scores))
        kickoff = min((_utc(r[5]) for r in group))
        assumed_score_time = kickoff + timedelta(hours=4)
        score_times = [
            min(_utc(r[10]), assumed_score_time)
            for r in group if r[10] is not None
        ]
        score_available_at = min(score_times) if score_times else assumed_score_time

        if as_of is not None and score_available_at > _utc(as_of):
            continue

        base_shot_times = [
            _utc(r[10]) for r in group
            if r[10] is not None and (r[8] is not None or r[9] is not None)
        ]
        shots_available_at = max(base_shot_times) if base_shot_times else None

        if hst is None or ast is None:
            fallback = _statsbomb_shots_for_group(group, statsbomb_candidates)
            if fallback is not None:
                if hst is None:
                    hst = fallback[0]
                if ast is None:
                    ast = fallback[1]
                fallback_available_at = fallback[2]
                shots_available_at = (
                    max(shots_available_at, fallback_available_at)
                    if shots_available_at is not None
                    else fallback_available_at
                )

        out.append(M.Result(
            first[3], first[4], hg, ag, kickoff, hst, ast,
            score_available_at, shots_available_at,
        ))
    return out


def finished_results(s: Session, league_id: int | None = None, as_of: datetime | None = None):
    """Finished (home, away, hg, ag) results, one row per real match even if several sources hold it."""
    return [
        (r.home, r.away, r.hg, r.ag)
        for r in finished_matches(
            s, league_id, as_of, strict_fetch_as_of=as_of is not None
        )
    ]


STAT_LINES = {"corners": MS.CORNER_LINES, "cards": MS.CARD_LINES}
_STAT_COLUMNS = {
    "corners": (D.Fixture.home_corners, D.Fixture.away_corners),
    "fouls": (D.Fixture.home_fouls, D.Fixture.away_fouls),
}


def stat_matches(s: Session, stat: str, league_id: int | None = None,
                 as_of: datetime | None = None) -> list[MS.Match]:
    """Merge consistent finished-match statistics across provider copies."""
    home, away = aliased(D.Team), aliased(D.Team)
    if stat == "cards":
        cols = [
            D.Fixture.home_yellows, D.Fixture.home_reds,
            D.Fixture.away_yellows, D.Fixture.away_reds,
        ]
    elif stat in ("first_half", "second_half"):
        cols = [
            D.Fixture.home_half_goals, D.Fixture.away_half_goals,
            D.Fixture.home_goals, D.Fixture.away_goals,
        ]
    else:
        hc, ac = _STAT_COLUMNS[stat]
        cols = [hc, ac]

    q = (
        select(
            D.Fixture.league_id, D.Fixture.home_team_id, D.Fixture.away_team_id,
            home.name, away.name, D.Fixture.kickoff,
            D.Fixture.home_goals, D.Fixture.away_goals, *cols,
        )
        .join(home, home.id == D.Fixture.home_team_id)
        .join(away, away.id == D.Fixture.away_team_id)
        .where(
            D.Fixture.status == "FINISHED",
            D.Fixture.home_goals.is_not(None),
            D.Fixture.away_goals.is_not(None),
        )
    )
    if league_id:
        q = q.where(D.Fixture.league_id == league_id)
    if as_of is not None:
        q = q.where(D.Fixture.kickoff < as_of, D.Fixture.fetched_at <= as_of)

    out = []
    for group in _fixture_row_groups(list(s.execute(q))):
        scores = {(r[6], r[7]) for r in group}
        if len(scores) != 1:
            continue

        values = _consistent_columns(group, 8, len(cols))
        if values is None or any(v is None for v in values):
            continue

        if stat == "cards":
            hy, hr, ay, ar = values
            hv, av = hy + 2 * hr, ay + 2 * ar
        elif stat in ("first_half", "second_half"):
            hh, ah, hf, af = values
            if hh > hf or ah > af:
                continue
            hv, av = (hh, ah) if stat == "first_half" else (hf - hh, af - ah)
        else:
            hv, av = values

        first = group[0]
        kickoff = min((_utc(r[5]) for r in group))
        out.append(MS.Match(first[3], first[4], float(hv), float(av), kickoff))
    return out


def _stat_rates(s: Session, stat: str, league_id: int | None):
    cache = s.info.setdefault("stat_rates", {})
    key = (stat, league_id)
    if key not in cache:
        try:
            cache[key] = MS.fit_rates(stat_matches(s, stat, league_id))
        except ValueError:
            cache[key] = None
    return cache[key]


def predict_match_stats(s: Session, fx: D.Fixture, stat: str) -> dict | None:
    """Descriptive corners/cards estimate for one fixture: team form, expected total, over/under.

    Not a market edge — see football_hunter/analytics/match_stats.py. Returns None without data.
    """
    rates = _stat_rates(s, stat, fx.league_id)
    if rates is None:
        return None
    home, away = fx.home_team.name, fx.away_team.name
    exp = MS.expected(rates, home, away)
    if exp is None:
        return None
    exp_home, exp_away = exp
    total = exp_home + exp_away
    return {
        "stat": stat, "expected_home": exp_home, "expected_away": exp_away, "expected_total": total,
        "league_average": rates.match_avg, "over_under": MS.over_under(total, STAT_LINES[stat]),
        "home_form": rates.teams.get(home), "away_form": rates.teams.get(away),
    }


def team_profile(s: Session, team_name: str, matches: int = 12) -> dict | None:
    """Everything the stored data knows about one team, from every engine that has data.

    Returns ``None`` when the team is not in storage at all. Each section is independently
    optional: a section with no data is left out rather than filled with a guess, and the
    caller is told which league the rate-based sections were computed in, since those rates
    are always relative to one competition.
    """
    engine = elo_engine(s)
    table = engine.table()
    if not table:
        return None
    best = max(((team_similarity(team_name, row[0]), n) for n, row in enumerate(table)), default=(0.0, -1))
    score, index = best
    if score < 0.78:
        return None
    name, rating, games = table[index]
    key = canonical_key(name)
    rows = s.execute(
        select(D.Fixture, D.League.name).outerjoin(D.League, D.League.id == D.Fixture.league_id)
        .where(D.Fixture.status == "FINISHED", D.Fixture.home_goals.is_not(None))
        .order_by(D.Fixture.kickoff.desc())).all()
    played, league_counts, league_id = [], {}, None
    seen: set[tuple] = set()
    for fx, league in rows:
        home_key, away_key = canonical_key(fx.home_team.name), canonical_key(fx.away_team.name)
        if key not in (home_key, away_key):
            continue
        ident = (fx.home_team_id, fx.away_team_id, _utc(fx.kickoff).date())
        if ident in seen:
            continue
        seen.add(ident)
        at_home = home_key == key
        played.append({
            "opponent": fx.away_team.name if at_home else fx.home_team.name, "home": at_home,
            "gf": fx.home_goals if at_home else fx.away_goals,
            "ga": fx.away_goals if at_home else fx.home_goals,
            "kickoff": _utc(fx.kickoff), "league": league,
        })
        league_counts[league] = league_counts.get(league, 0) + 1
        if league_id is None and fx.league_id:
            league_id = fx.league_id
    if not played:
        return None
    recent = played[:matches]
    points = sum(3 if m["gf"] > m["ga"] else 1 if m["gf"] == m["ga"] else 0 for m in recent)
    form = {
        "n": len(recent), "ppg": points / len(recent),
        "wins": sum(1 for m in recent if m["gf"] > m["ga"]),
        "draws": sum(1 for m in recent if m["gf"] == m["ga"]),
        "losses": sum(1 for m in recent if m["gf"] < m["ga"]),
        "gf": sum(m["gf"] for m in recent) / len(recent), "ga": sum(m["ga"] for m in recent) / len(recent),
        "clean_sheets": sum(1 for m in recent if m["ga"] == 0) / len(recent),
        "failed_to_score": sum(1 for m in recent if m["gf"] == 0) / len(recent),
    }
    league = max(league_counts, key=lambda k: league_counts[k]) if league_counts else None
    stats: dict[str, dict] = {}
    for stat in ("corners", "cards", "first_half", "second_half"):
        rates = _stat_rates(s, stat, league_id)
        rate = rates.teams.get(name) if rates else None
        if rate is not None and rate.matches >= MS.MIN_MATCHES:
            stats[stat] = {"produced": rate.produced, "conceded": rate.conceded, "matches": rate.matches,
                           "league_average": rates.match_avg / 2 if rates else None}
    now = datetime.now(timezone.utc)
    fixtures = []
    for fx in fixtures_between(s, now, now + timedelta(days=14)):
        if key not in (canonical_key(fx.home_team.name), canonical_key(fx.away_team.name)):
            continue
        probabilities = internal_elo_probabilities(s, fx)
        fixtures.append({"fixture": fx, "probabilities": probabilities})
        if len(fixtures) >= 5:
            break
    return {
        "name": name, "rating": rating, "rank": index + 1, "rated_teams": len(table), "games": games,
        "league": league, "form": form, "recent": recent[:6], "stats": stats, "fixtures": fixtures,
        "neighbours": [row for row in table[max(0, index - 2): index + 3] if row[0] != name],
    }


HALF_MARKETS = ("1X2", "OU0.5", "OU1.5", "OU2.5", "BTTS")


def predict_halves(s: Session, fx: D.Fixture) -> dict | None:
    """Each half modelled on its own: expected goals, result and over/under within the half.

    Goals in a half are modelled as independent Poisson draws from the two sides'
    time-weighted scoring and conceding rates **for that half**, so a team that starts
    slowly and finishes strongly is not averaged into a flat 90-minute rate. The
    Dixon-Coles low-score correction is left off here: it is fitted for full matches, and
    a half is a different scoring process.
    """
    out: dict[str, dict] = {}
    for half in ("first_half", "second_half"):
        rates = _stat_rates(s, half, fx.league_id)
        if rates is None:
            continue
        exp = MS.expected(rates, fx.home_team.name, fx.away_team.name)
        if exp is None:
            continue
        exp_home, exp_away = exp
        matrix = M.score_matrix(max(exp_home, 1e-6), max(exp_away, 1e-6), rho=0.0)
        markets = M.market_probabilities(matrix)
        out[half] = {
            "expected_home": exp_home, "expected_away": exp_away, "expected_total": exp_home + exp_away,
            "league_average": rates.match_avg,
            "markets": {k: v for k, v in markets.items() if k in HALF_MARKETS},
            "home_form": rates.teams.get(fx.home_team.name), "away_form": rates.teams.get(fx.away_team.name),
        }
    if not out:
        return None
    if len(out) == 2:
        first, second = out["first_half"], out["second_half"]
        total = first["expected_total"] + second["expected_total"]
        out["split"] = {
            "first_share": first["expected_total"] / total if total > 0 else None,
            "second_share": second["expected_total"] / total if total > 0 else None,
            "busier_half": "second" if second["expected_total"] > first["expected_total"] else "first",
        }
    return out


def predict_fixture(s: Session, fx: D.Fixture) -> dict | None:
    """Returns prediction dict or None if data is insufficient (never fabricated).

    Ratings weigh recent matches more and blend goals with shots on target; probabilities
    are then corrected by the calibration learned walk-forward from stored results.
    """
    kickoff = _utc(fx.kickoff)
    # One "now" per session: every upcoming fixture of a league is rated as of the same moment,
    # so a league is fitted once per press. A fresh clock on each call made every cache key
    # unique and refitted the league for every fixture.
    now = s.info.setdefault("prediction_now", datetime.now(timezone.utc))
    prediction_as_of = min(kickoff, now)
    cache = s.info.setdefault("ratings_by_league", {})
    cache_key = (fx.league_id, prediction_as_of)
    if cache_key in cache:
        ratings = cache[cache_key]
    else:
        results = finished_matches(s, fx.league_id, as_of=prediction_as_of)
        try:
            ratings = (
                M.fit_ratings(results, now=prediction_as_of)
                if len(results) >= 30 else None
            )
        except M.InsufficientData:
            ratings = None
        cache[cache_key] = ratings
    if ratings is None:
        return None
    try:
        pred = M.predict_match(ratings, fx.home_team.name, fx.away_team.name)
    except M.InsufficientData:
        return None
    if "calibration" not in s.info:
        s.info["calibration"] = model_calibration(s)
    calibrator = s.info["calibration"]["calibrator"]
    pred["raw_markets"] = pred["markets"]
    pred["calibrated"] = calibrator.applies_to(kickoff)
    if pred["calibrated"]:
        pred["markets"] = calibrator.apply(pred["markets"])
    pred["shots_used"] = ratings.shots_used
    return pred


_CALIBRATION_CACHE: dict = {}


def model_calibration(s: Session) -> dict:
    """Walk-forward predictions on every stored league, the fitted calibrator and an accuracy report.

    Rebuilt only when the stored results change (a few seconds for ~8,000 matches).
    """
    from football_hunter.analytics import calibration as C

    finished = (D.Fixture.status == "FINISHED", D.Fixture.home_goals.is_not(None), D.Fixture.away_goals.is_not(None))
    count, newest = s.execute(select(func.count(D.Fixture.id), func.max(D.Fixture.id)).where(*finished)).one()
    shots = s.scalar(select(func.count(D.Fixture.id)).where(*finished, D.Fixture.home_shots_target.is_not(None)))
    latest_fixture_fetch = s.scalar(
        select(func.max(D.Fixture.fetched_at)).where(*finished)
    )
    latest_stats_fetch = s.scalar(select(func.max(D.MatchStatistic.fetched_at)))
    key = (
        str(s.get_bind().url), count or 0, newest, shots or 0,
        latest_fixture_fetch, latest_stats_fetch,
    )
    if _CALIBRATION_CACHE.get("key") == key:
        return _CALIBRATION_CACHE["value"]
    by_league: dict = {}
    for league_id in s.scalars(select(D.Fixture.league_id).where(*finished).distinct()):
        if league_id is not None:
            by_league[league_id] = finished_matches(s, league_id)
    samples = C.walk_forward_samples(by_league)
    closing_index = closing_odds_index(s) if samples else {}
    closing: dict[int, dict] = {}
    for i, sample in enumerate(samples):
        prices = closing_index.get((canonical_key(sample["home"]), canonical_key(sample["away"]),
                                    sample["kickoff"].date()), {})
        entry: dict = {}
        one = [prices.get(("1X2", k)) for k in C.OUTCOMES]
        if all(one):
            entry["1X2"] = tuple(MK.shin_probabilities(one)[0])  # type: ignore[arg-type]
        ou = [prices.get(("OU2.5", "over")), prices.get(("OU2.5", "under"))]
        if all(ou):
            entry["OU2.5"] = MK.shin_probabilities(ou)[0][0]  # type: ignore[arg-type]
        if entry:
            closing[i] = entry
    report = C.accuracy_report(samples, closing)
    value = {"calibrator": C.proven_calibrator(samples, report), "report": report,
             "samples": len(samples), "leagues": sum(1 for rows in by_league.values() if rows),
             "matches": sum(len(rows) for rows in by_league.values()),
             "with_shots": sum(1 for rows in by_league.values() for r in rows if r.hst is not None)}
    _CALIBRATION_CACHE.update(key=key, value=value)
    return value


def store_predictions(s: Session, fx: D.Fixture, pred: dict):
    # Only persist markets whose final outcomes can be settled from fixture scores.
    settleable = {"1X2", "DC", "BTTS", "OU0.5", "OU1.5", "OU2.5", "OU3.5"}
    for market, sels in pred["markets"].items():
        if market not in settleable:
            continue
        for sel, p in sels.items():
            exists = s.scalar(select(D.Prediction).where(
                D.Prediction.fixture_id == fx.id, D.Prediction.market == market,
                D.Prediction.selection == sel, D.Prediction.model_version == MODEL_VERSION))
            if not exists:
                s.add(D.Prediction(fixture_id=fx.id, market=market, selection=sel, probability=p,
                                   model_version=MODEL_VERSION))


def prefetch_latest_odds(s: Session, fixture_ids: list[int]) -> dict:
    """Latest stored price per (fixture, market, selection, bookmaker), in one query.

    A sync stores thousands of quotes. Asking the database for the previous price of each one
    separately blocks the event loop long enough for Discord to report a stalled heartbeat, so
    the whole set is loaded once and kept in the session.
    """
    cache: dict[tuple[int, str, str, int], D.OddsHistory] = {}
    if not fixture_ids:
        return cache
    for start in range(0, len(fixture_ids), 500):
        rows = s.scalars(select(D.OddsHistory)
                         .where(D.OddsHistory.fixture_id.in_(fixture_ids[start:start + 500]))
                         .order_by(D.OddsHistory.captured_at, D.OddsHistory.id))
        for row in rows:  # ascending, so the last write per key is the latest
            cache[(row.fixture_id, row.market, row.selection, row.bookmaker_id)] = row
    s.info["latest_odds"] = cache
    return cache


def add_odds(s: Session, fixture_id: int, market: str, selection: str, odds: float, bookmaker: str = "manual",
             source: str = "user", captured_at: datetime | None = None) -> bool:
    """Persist only actual price changes; repeated scans must not inflate history."""
    if odds is None or odds <= 1.0:
        return False
    books = s.info.setdefault("bookmaker_by_name", {})
    bk = books.get(bookmaker)
    if bk is None:
        bk = s.scalar(select(D.Bookmaker).where(D.Bookmaker.name == bookmaker))
        if bk is None:
            bk = D.Bookmaker(name=bookmaker)
            s.add(bk)
            s.flush()
        books[bookmaker] = bk
    cache = s.info.get("latest_odds")
    key = (fixture_id, market, selection, bk.id)
    if cache is not None:
        latest = cache.get(key)
    else:
        latest = s.scalar(select(D.OddsHistory).where(
            D.OddsHistory.fixture_id == fixture_id, D.OddsHistory.market == market,
            D.OddsHistory.selection == selection, D.OddsHistory.bookmaker_id == bk.id)
            .order_by(D.OddsHistory.captured_at.desc(), D.OddsHistory.id.desc()).limit(1))
    if latest is not None and abs(float(latest.odds) - float(odds)) < 0.0001:
        return False
    stamp = _utc(captured_at) if captured_at else datetime.now(timezone.utc)
    if latest is not None and _utc(latest.captured_at) > stamp:
        return False  # an older snapshot must never overwrite a newer price
    row = D.OddsHistory(fixture_id=fixture_id, bookmaker_id=bk.id, market=market, selection=selection,
                        odds=odds, is_opening=latest is None, source=source, captured_at=stamp)
    s.add(row)
    if cache is not None:
        cache[key] = row  # keep the cache true for later quotes in the same sync
    return True


def _same_competition(left_id, left_name, right_id, right_name) -> bool:
    """Match competitions across providers without merging league and cup fixtures."""
    if left_id is not None and right_id is not None and left_id == right_id:
        return True
    left_key = canonical_key(left_name or "")
    right_key = canonical_key(right_name or "")
    return bool(left_key and right_key and left_key == right_key)


def group_fixtures(rows: list[D.Fixture]) -> list[list[D.Fixture]]:
    """Group cross-source records only when teams, competition and kickoff match."""
    groups: list[list[D.Fixture]] = []
    index: dict[tuple[str, str], list[list[D.Fixture]]] = {}
    for fx in sorted(rows, key=lambda f: (_utc(f.kickoff), f.source != "football-data.org", f.id)):
        key = (canonical_key(fx.home_team.name), canonical_key(fx.away_team.name))
        league_name = fx.league.name if fx.league else ""
        for group in index.get(key, []):
            primary = group[0]
            primary_league_name = primary.league.name if primary.league else ""
            same_competition = _same_competition(
                primary.league_id, primary_league_name, fx.league_id, league_name
            )
            if (same_competition and
                    abs((_utc(primary.kickoff) - _utc(fx.kickoff)).total_seconds()) <= 30 * 3600):
                group.append(fx)
                break
        else:
            group = [fx]
            groups.append(group)
            index.setdefault(key, []).append(group)
    return groups


def sibling_ids(s: Session, fx: D.Fixture) -> list[int]:
    """Find cross-source records of the same teams and competition without N+1 queries."""
    ko = _utc(fx.kickoff)
    home, away = aliased(D.Team), aliased(D.Team)
    rows = s.execute(
        select(D.Fixture.id, home.name, away.name, D.Fixture.league_id, D.League.name)
        .join(home, home.id == D.Fixture.home_team_id)
        .join(away, away.id == D.Fixture.away_team_id)
        .outerjoin(D.League, D.League.id == D.Fixture.league_id)
        .where(D.Fixture.kickoff >= ko - timedelta(hours=30),
               D.Fixture.kickoff <= ko + timedelta(hours=30))
        .order_by(D.Fixture.kickoff, D.Fixture.id)
    ).all()
    target = next((row for row in rows if row[0] == fx.id), None)
    if target is None:
        return [fx.id]
    _, target_home, target_away, target_league_id, target_league_name = target
    key = (canonical_key(target_home), canonical_key(target_away))
    return [fx.id] + [
        fixture_id for fixture_id, h, a, league_id, league_name in rows
        if fixture_id != fx.id
        and (canonical_key(h), canonical_key(a)) == key
        and _same_competition(target_league_id, target_league_name, league_id, league_name)
    ]


def odds_quotes(s: Session, fixture_ids: list[int]) -> list[MK.Quote]:
    if not fixture_ids:
        return []
    rows = s.execute(
        select(D.OddsHistory, D.Bookmaker.name)
        .join(D.Bookmaker, D.OddsHistory.bookmaker_id == D.Bookmaker.id)
        .where(D.OddsHistory.fixture_id.in_(fixture_ids), D.OddsHistory.source != CLOSING_SOURCE)
        .order_by(D.OddsHistory.captured_at, D.OddsHistory.id)
    ).all()
    return [MK.Quote(book, q.market, q.selection, float(q.odds), _utc(q.captured_at), bool(q.is_opening))
            for q, book in rows]


def best_prices(quotes: list[MK.Quote], max_age_hours: float | None = None
                ) -> dict[tuple[str, str], tuple[float, datetime, str]]:
    """Best purchasable latest price per (market, selection) — aggregated feed columns excluded."""
    latest: dict[tuple[str, str, str], MK.Quote] = {}
    for q in quotes:
        latest[(q.market, q.selection, q.bookmaker)] = q
    out: dict[tuple[str, str], tuple[float, datetime, str]] = {}
    for (market, selection, book), q in latest.items():
        if book in MK.SYNTHETIC_BOOKS:
            continue
        if max_age_hours is not None and age_hours(q.captured_at) > max_age_hours:
            continue
        current = out.get((market, selection))
        if current is None or q.odds > current[0]:
            out[(market, selection)] = (q.odds, q.captured_at, book)
    return out


def latest_odds(s: Session, fixture_id: int) -> dict[tuple[str, str], tuple[float, datetime]]:
    """Best current purchasable price per market/selection across all records of the fixture."""
    fx = s.get(D.Fixture, fixture_id)
    ids = sibling_ids(s, fx) if fx else [fixture_id]
    return {key: (price, captured) for key, (price, captured, _book) in best_prices(odds_quotes(s, ids), max_age_hours=24).items()}


def build_candidates(s: Session, max_age_hours: float = 24) -> list[T.Candidate]:
    """Build fresh value candidates using the best purchasable quote and no-vig market context."""
    now = datetime.now(timezone.utc)
    cands = []
    for group in group_fixtures(fixtures_between(s, now, now + timedelta(days=3))):
        fx = group[0]
        if fx.status not in ("SCHEDULED", "TIMED"):
            continue
        fixture_age = min(age_hours(x.fetched_at) for x in group)
        if fixture_age > max_age_hours:
            continue
        pred = predict_fixture(s, fx)
        if not pred:
            continue
        quotes = odds_quotes(s, [x.id for x in group])
        if not quotes:
            continue
        latest: dict[tuple[str, str, str], MK.Quote] = {}
        opening: dict[tuple[str, str, str], MK.Quote] = {}
        for quote in quotes:
            key = (quote.market, quote.selection, quote.bookmaker)
            opening.setdefault(key, quote)
            latest[key] = quote
        bookmaker_markets: dict[str, dict[str, dict[str, float]]] = {}
        for (market, selection, bookmaker_name), quote in latest.items():
            if bookmaker_name == "Market Max":
                continue
            if age_hours(quote.captured_at) <= max_age_hours:
                bookmaker_markets.setdefault(bookmaker_name, {}).setdefault(market, {})[selection] = float(quote.odds)
        fair_market = fair_probabilities_by_bookmaker(bookmaker_markets)
        best_quotes: dict[tuple[str, str], tuple[float, str, float, float | None]] = {}
        for (market, selection, bookmaker_name), quote in latest.items():
            if bookmaker_name in MK.SYNTHETIC_BOOKS:
                continue
            data_age = max(age_hours(quote.captured_at), fixture_age)
            if data_age > max_age_hours or quote.odds <= 1.0:
                continue
            key = (market, selection)
            current = best_quotes.get(key)
            if current is None or quote.odds > current[0]:
                first = opening.get((market, selection, bookmaker_name))
                opening_price = float(first.odds) if first is not None else float(quote.odds)
                movement_pct = ((float(quote.odds) / opening_price) - 1.0) * 100 if opening_price > 0 else None
                best_quotes[key] = (float(quote.odds), bookmaker_name, data_age, movement_pct)
        for (market, selection), (price, bookmaker_name, data_age, movement_pct) in best_quotes.items():
            probability = pred["markets"].get(market, {}).get(selection)
            if probability is None or not 0 < probability < 1:
                continue
            market_probability = fair_market.get((market, selection))
            disagreement = abs(probability - market_probability) if market_probability is not None else 0.0
            uncertainty = min(0.20, 0.03 + min(data_age, 48) * 0.001 + disagreement * 0.15)
            cands.append(T.Candidate(
                fixture_id=fx.id, match=f"{fx.home_team.name} - {fx.away_team.name}",
                league=fx.league.name if fx.league else "", market=market, selection=selection,
                odds=price, prob=probability, data_age_hours=data_age, uncertainty=uncertainty,
                reason=f"xG {pred['xg_home']:.2f}-{pred['xg_away']:.2f}; best price {bookmaker_name}",
                odds_source=bookmaker_name, market_prob=market_probability, movement_pct=movement_pct,
            ))
    return cands


def user_bets(s: Session, user: D.User) -> list[dict]:
    return [dict(league=b.league, market=b.market, odds=b.odds, stake=b.stake, result=b.result,
                 is_accumulator=b.is_accumulator)
            for b in s.scalars(select(D.HistoricalBet).where(D.HistoricalBet.user_id == user.id))]


def bankroll_move(s: Session, user: D.User, kind: str, amount: float):
    signed = amount if kind in ("deposit", "payout") else -amount
    if user.bankroll + signed < 0:
        raise ValueError("insufficient_bankroll")
    user.bankroll += signed
    s.add(D.BankrollTransaction(user_id=user.id, kind=kind, amount=signed))


def evaluate_predictions(s: Session) -> int:
    """Settle predictions of finished fixtures and compute model metrics."""
    from football_hunter.analytics import metrics as X
    n = 0
    for p in s.scalars(select(D.Prediction).where(D.Prediction.outcome.is_(None))):
        fx = s.get(D.Fixture, p.fixture_id)
        if fx.status != "FINISHED" or fx.home_goals is None:
            continue
        h, a = fx.home_goals, fx.away_goals
        tot = h + a
        res = {
            ("1X2", "home"): h > a, ("1X2", "draw"): h == a, ("1X2", "away"): h < a,
            ("DC", "1X"): h >= a, ("DC", "X2"): h <= a, ("DC", "12"): h != a,
            ("BTTS", "yes"): h > 0 and a > 0, ("BTTS", "no"): h == 0 or a == 0,
        }
        for line in (0.5, 1.5, 2.5, 3.5):
            res[(f"OU{line}", "over")] = tot > line
            res[(f"OU{line}", "under")] = tot < line
        key = (p.market, p.selection)
        if key in res:
            p.outcome = res[key]
            n += 1
    s.flush()
    rows = s.execute(select(D.Prediction.market, D.Prediction.model_version, D.Prediction.probability,
                            D.Prediction.outcome).where(D.Prediction.outcome.is_not(None))).all()
    groups: dict = {}
    for m, v, pr, o in rows:
        groups.setdefault((v, m), []).append((pr, o))
    for (v, m), vals in groups.items():
        pr, oc = [x[0] for x in vals], [x[1] for x in vals]
        metrics = {
            "n": len(vals),
            "brier": X.brier(pr, oc),
            "log_loss": X.log_loss(pr, oc),
            "accuracy": X.accuracy(pr, oc),
        }
        existing = list(s.scalars(
            select(D.ModelPerformance)
            .where(D.ModelPerformance.model_version == v, D.ModelPerformance.market == m)
            .order_by(D.ModelPerformance.computed_at.desc(), D.ModelPerformance.id.desc())
        ))
        if existing:
            summary = existing[0]
            summary.n = metrics["n"]
            summary.brier = metrics["brier"]
            summary.log_loss = metrics["log_loss"]
            summary.accuracy = metrics["accuracy"]
            summary.computed_at = datetime.now(timezone.utc)
            # Clean up any duplicate summaries left by earlier scheduled runs.
            for duplicate in existing[1:]:
                s.delete(duplicate)
        else:
            s.add(D.ModelPerformance(model_version=v, market=m, **metrics))
    return n


def result_index(s: Session) -> O.ResultIndex:
    """Finished results across providers, keeping the earliest known snapshot per match."""
    selected: dict[tuple[str, str, object], O.Result] = {}
    q = select(D.Fixture).where(D.Fixture.status == "FINISHED", D.Fixture.home_goals.is_not(None),
                                D.Fixture.away_goals.is_not(None))
    for f in s.scalars(q):
        ko = _utc(f.kickoff)
        fetched = _utc(f.fetched_at) if f.fetched_at is not None else None
        key = (canonical_key(f.home_team.name), canonical_key(f.away_team.name), ko.date())
        candidate = O.Result(ko, f.league.name if f.league else None, f.home_team.name, f.away_team.name,
                             f.home_goals, f.away_goals, fetched)
        current = selected.get(key)
        if current is None or (
            fetched is not None and (current.fetched_at is None or fetched < current.fetched_at)
        ):
            selected[key] = candidate
    return O.ResultIndex(list(selected.values()))


def scan_opportunities(s: Session, days: int = 3, league: str | None = None, now: datetime | None = None,
                       index: O.ResultIndex | None = None, fixture_ids: set[int] | None = None) -> list[dict]:
    """Analyse every upcoming fixture once (cross-source duplicates merged)."""
    now = now or datetime.now(timezone.utc)
    index = index or result_index(s)
    out = []
    for group in group_fixtures(fixtures_between(s, now, now + timedelta(days=days))):
        if fixture_ids is not None and not fixture_ids & {x.id for x in group}:
            continue
        fx = group[0]
        if fx.status not in ("SCHEDULED", "TIMED"):
            continue
        if league and league.lower() not in (fx.league.name if fx.league else "").lower():
            continue
        odds = {k: v[0] for k, v in best_prices(odds_quotes(s, [x.id for x in group]), max_age_hours=24).items()}
        pred = predict_fixture(s, fx)
        if pred:
            # Persist every scanned model probability so completed fixtures can
            # later be settled and included in Brier/log-loss performance reports.
            store_predictions(s, fx, pred)
        model = {(m, sel): p for m, sels in pred["markets"].items() for sel, p in sels.items()} if pred else None
        a = O.analyze_fixture(index, fx.home_team.name, fx.away_team.name, fx.league.name if fx.league else None,
                              _utc(fx.kickoff), data_age_hours=min(age_hours(x.fetched_at) for x in group),
                              model=model, odds=odds or None, source_count=len({x.source for x in group}))
        out.append({"fixture": fx, "analysis": a, "group_ids": [x.id for x in group], "prediction": pred,
                    "data_age_hours": min(age_hours(x.fetched_at) for x in group)})
    return out


def rank_opportunities(scans: list[dict], market: str | None = None) -> list[dict]:
    """Rank by quality-adjusted score; fixtures with insufficient data are never ranked."""
    ranked = []
    for item in scans:
        a = item["analysis"]
        if "markets" not in a:
            continue
        for key, m in a["markets"].items():
            if market and key != market:
                continue
            ranked.append({"fixture": item["fixture"], "analysis": a, "key": key, "market": m})
    return sorted(ranked, key=lambda r: (r["market"]["overall"], r["market"]["probability"]), reverse=True)


# ---------------------------------------------------------------------------
# External model signals (ClubElo) and history with closing prices
# ---------------------------------------------------------------------------

def store_external_signals(s: Session, fixture_id: int, source: str, probabilities: dict[tuple[str, str], float],
                           fetched_at: datetime | None = None) -> int:
    stamp = _utc(fetched_at) if fetched_at else datetime.now(timezone.utc)
    existing = {(r.market, r.selection): r for r in s.scalars(select(D.ExternalSignal).where(
        D.ExternalSignal.fixture_id == fixture_id, D.ExternalSignal.source == source))}
    n = 0
    for (market, selection), probability in probabilities.items():
        if not 0 < probability < 1:
            continue
        row = existing.get((market, selection))
        if row is None:
            s.add(D.ExternalSignal(fixture_id=fixture_id, source=source, market=market, selection=selection,
                                   probability=float(probability), fetched_at=stamp))
        else:
            row.probability, row.fetched_at = float(probability), stamp
        n += 1
    return n


_ELO_CACHE: dict = {}


def elo_engine(s: Session):
    """Internal Elo ratings from every stored finished result (one row per real match).

    Rebuilt only when the number of stored results changes, so repeated scans stay cheap.
    """
    from football_hunter.analytics.elo import EloEngine, EloParams, Match

    finished = (D.Fixture.status == "FINISHED", D.Fixture.home_goals.is_not(None), D.Fixture.away_goals.is_not(None))
    count, newest = s.execute(select(func.count(D.Fixture.id), func.max(D.Fixture.id)).where(*finished)).one()
    key = (str(s.get_bind().url), count or 0, newest)
    if _ELO_CACHE.get("key") == key:
        return _ELO_CACHE["engine"]
    rows = s.execute(
        select(D.Fixture, D.League.code).outerjoin(D.League, D.Fixture.league_id == D.League.id)
        .where(D.Fixture.status == "FINISHED", D.Fixture.home_goals.is_not(None), D.Fixture.away_goals.is_not(None))
        .order_by(D.Fixture.kickoff)).all()
    seen, matches = set(), []
    for fx, code in rows:
        ident = (canonical_key(fx.home_team.name), canonical_key(fx.away_team.name), _utc(fx.kickoff).date())
        if ident in seen:
            continue
        seen.add(ident)
        matches.append(Match(_utc(fx.kickoff), code, fx.home_team.name, fx.away_team.name, fx.home_goals, fx.away_goals))
    engine = EloEngine.build(matches, EloParams(k=20.0, home_advantage=40.0))
    _ELO_CACHE.update(key=key, engine=engine)
    return engine


def internal_elo_probabilities(s: Session, fx: D.Fixture) -> dict[tuple[str, str], float]:
    engine = elo_engine(s)
    probs = engine.probabilities(fx.home_team.name, fx.away_team.name, fx.league.code if fx.league else None,
                                 _utc(fx.kickoff))
    return probs or {}


def external_probabilities(s: Session, fixture_ids: list[int], source: str = ELO_SOURCE,
                           max_age_hours: float = 72) -> dict[tuple[str, str], float]:
    if not fixture_ids:
        return {}
    out: dict[tuple[str, str], tuple[float, datetime]] = {}
    for row in s.scalars(select(D.ExternalSignal).where(D.ExternalSignal.fixture_id.in_(fixture_ids),
                                                        D.ExternalSignal.source == source)):
        if age_hours(row.fetched_at) > max_age_hours:
            continue
        key = (row.market, row.selection)
        if key not in out or _utc(row.fetched_at) > out[key][1]:
            out[key] = (row.probability, _utc(row.fetched_at))
    return {k: v[0] for k, v in out.items()}


async def sync_clubelo(s: Session, provider) -> tuple[int, list[str]]:
    """Attach ClubElo outcome probabilities to stored upcoming fixtures."""
    try:
        rows = await provider.elo_fixtures()
    except DataUnavailable as exc:
        record_source(s, provider.name, False, provider.reliability, str(exc))
        return 0, [str(exc)]
    now = datetime.now(timezone.utc)
    candidates = [(fx.home_team.name, fx.away_team.name, _utc(fx.kickoff), fx)
                  for fx in fixtures_between(s, now - timedelta(hours=6), now + timedelta(days=10))
                  if fx.status in ("SCHEDULED", "TIMED")]
    n = 0
    for row in rows:
        for fx in match_all(row.home, row.away, row.kickoff, candidates, tolerance_hours=14):
            n += bool(store_external_signals(s, fx.id, ELO_SOURCE, row.probabilities))
    record_source(s, provider.name, True, provider.reliability)
    return n, []


async def sync_history_with_closing_odds(s: Session, provider, seasons: int = 2,
                                         prefetched: tuple | None = None) -> tuple[int, int, list[str]]:
    """Import finished results plus closing prices (football-data.co.uk) for deep, honest backtests.

    ``prefetched`` lets callers download outside the shared write lock and only store inside it.
    """
    try:
        fixtures, closing, errors = prefetched if prefetched is not None else await provider.results(seasons=seasons)
    except DataUnavailable as exc:
        record_source(s, provider.name, False, provider.reliability, str(exc))
        return 0, 0, [str(exc)]
    count = upsert_fixtures(s, fixtures)
    stored = {fx.external_id: fx.id for fx in s.scalars(select(D.Fixture).where(
        D.Fixture.source == provider.name, D.Fixture.status == "FINISHED"))}
    have_closing = {
        (fixture_id, bookmaker_id, market, selection)
        for fixture_id, bookmaker_id, market, selection in s.execute(
            select(
                D.OddsHistory.fixture_id,
                D.OddsHistory.bookmaker_id,
                D.OddsHistory.market,
                D.OddsHistory.selection,
            ).where(D.OddsHistory.source == CLOSING_SOURCE)
        )
    }
    books = s.info.setdefault("bookmaker_by_name", {})
    added = 0
    for ext_id, quotes in closing.items():
        fixture_id = stored.get(ext_id)
        if fixture_id is None:
            continue
        for q in quotes:
            bk = books.get(q.bookmaker) or s.scalar(
                select(D.Bookmaker).where(D.Bookmaker.name == q.bookmaker)
            )
            if bk is None:
                bk = D.Bookmaker(name=q.bookmaker)
                s.add(bk)
                s.flush()
            books[q.bookmaker] = bk

            price_key = (fixture_id, bk.id, q.market, q.selection)
            if price_key in have_closing:
                continue

            s.add(D.OddsHistory(
                fixture_id=fixture_id,
                bookmaker_id=bk.id,
                market=q.market,
                selection=q.selection,
                odds=q.odds,
                is_opening=False,
                source=CLOSING_SOURCE,
                captured_at=_utc(q.kickoff),
            ))
            have_closing.add(price_key)
            added += 1
    record_source(s, provider.name, True, provider.reliability)
    return count, added, errors


def closing_odds_index(s: Session) -> dict[tuple[str, str, object], dict[tuple[str, str], float]]:
    """Closing prices of finished matches keyed by canonical teams and date (for ROI/CLV backtests)."""
    rows = s.execute(
        select(D.OddsHistory, D.Fixture, D.Bookmaker.name)
        .join(D.Fixture, D.OddsHistory.fixture_id == D.Fixture.id)
        .join(D.Bookmaker, D.OddsHistory.bookmaker_id == D.Bookmaker.id)
        .where(D.OddsHistory.source == CLOSING_SOURCE)
    ).all()
    out: dict[tuple[str, str, object], dict[tuple[str, str], float]] = {}
    priority: dict[tuple, int] = {}
    for odds, fx, book in rows:
        key = (canonical_key(fx.home_team.name), canonical_key(fx.away_team.name), _utc(fx.kickoff).date())
        rank = 2 if book == "Pinnacle" else 1
        sel_key = (odds.market, odds.selection)
        if priority.get((key, sel_key), 0) <= rank:
            out.setdefault(key, {})[sel_key] = float(odds.odds)
            priority[(key, sel_key)] = rank
    return out


# ---------------------------------------------------------------------------
# Intelligence: fuse model, form, market and Elo evidence for every fixture
# ---------------------------------------------------------------------------

def intelligence_scan(s: Session, days: int = 3, league: str | None = None, now: datetime | None = None,
                      max_age_hours: float = 24, mode: str = "balanced",
                      fixture_ids: set[int] | None = None) -> list[dict]:
    """Evaluate every market of every upcoming fixture with all available evidence.

    Returns one row per fixture: ``{"fixture", "group", "analysis", "market", "evaluations"}``.
    """
    now = now or datetime.now(timezone.utc)
    rows = []
    for scan in scan_opportunities(s, days=days, league=league, now=now, fixture_ids=fixture_ids):
        fx, analysis, ids = scan["fixture"], scan["analysis"], scan["group_ids"]
        quotes = odds_quotes(s, ids)
        market = MK.analyze_market(quotes, now=now, max_age_hours=max_age_hours)
        prices = best_prices(quotes, max_age_hours)
        # ClubElo when its feed answers, otherwise our own Elo computed from stored results.
        elo = external_probabilities(s, ids) or internal_elo_probabilities(s, fx)
        pred = scan.get("prediction")
        reliability = float(analysis.get("reliability", 0)) if "markets" in analysis else 0.0
        if "markets" not in analysis and pred:
            reliability = 35.0  # model available but not enough team history for the form scorer
        data_age = scan["data_age_hours"]
        evaluations = []
        for key, spec in O.MARKETS.items():
            m = analysis.get("markets", {}).get(key) if "markets" in analysis else None
            form_p = sum(m["team_rates"].values()) / 2 if m else None
            model_p = (pred or {}).get("markets", {}).get(spec.market, {}).get(spec.selection) if pred else None
            market_p, market_kind = MK.market_probability(market, spec.market, spec.selection)
            signals = F.build_signals(market_probability=market_p, market_kind=market_kind,
                                      market_quality=market["quality"], model_probability=model_p,
                                      form_probability=form_p, elo_probability=elo.get((spec.market, spec.selection)),
                                      reliability=reliability)
            if not signals:
                continue
            price = prices.get((spec.market, spec.selection))
            selection_market = (market["markets"].get(spec.market) or {}).get("selections", {}).get(spec.selection, {})
            interval = m["interval"] if m else None
            evaluation = F.evaluate(
                spec.market, spec.selection, spec.label, signals, reliability=reliability,
                interval_half_width=((interval[1] - interval[0]) / 2) if interval else 0.05,
                data_age_hours=max(data_age, age_hours(price[1])) if price else data_age,
                price=price[0] if price else None, bookmaker=price[2] if price else None,
                market_quality=market["quality"], movement=selection_market.get("movement"), mode=mode,
                base_rate=m["base_rate"] if m else None)
            if evaluation:
                evaluations.append(evaluation)
        rows.append({"fixture": fx, "group": tuple(sorted(ids)), "analysis": analysis, "market": market,
                     "evaluations": evaluations, "prediction": pred})
    return rows


def strongest_picks(scan_rows: list[dict], mode: str = "balanced", limit: int = 10, **filters) -> list[dict]:
    flat = [{"group": row["group"], "fixture": row["fixture"], "analysis": row["analysis"], "market": row["market"],
             "evaluation": e} for row in scan_rows for e in row["evaluations"]]
    return F.strongest(flat, mode=mode, limit=limit, **filters)
