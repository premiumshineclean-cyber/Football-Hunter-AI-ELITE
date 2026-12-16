
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select

from football_hunter import service as S
from football_hunter.data.providers import FixtureData
from football_hunter.db import models as D
from football_hunter.db.session import session_scope


def test_statsbomb_fills_missing_shots_across_leagues_without_time_leakage():
    now = datetime.now(timezone.utc)
    kickoff = now - timedelta(days=10)
    token = uuid4().hex

    home = f"Leverkusen {token}"
    statsbomb_home = f"Bayer Leverkusen {token}"
    away = f"Augsburg {token}"

    primary = FixtureData(
        "openfootball-test",
        f"primary-{token}",
        f"PRIMARY-{token}",
        "Primary league",
        home,
        away,
        kickoff,
        "FINISHED",
        2,
        1,
        now - timedelta(days=8),
        home_shots_target=9,
    )
    stats_fixture = FixtureData(
        "StatsBomb Open Data",
        f"statsbomb-{token}",
        f"SB-{token}",
        "StatsBomb competition",
        statsbomb_home,
        away,
        kickoff,
        "FINISHED",
        2,
        1,
        now - timedelta(days=8),
    )

    with session_scope() as session:
        S.upsert_fixtures(session, [primary, stats_fixture])

        primary_fx = session.scalar(select(D.Fixture).where(
            D.Fixture.source == "openfootball-test",
            D.Fixture.external_id == f"primary-{token}",
        ))
        sb_fx = session.scalar(select(D.Fixture).where(
            D.Fixture.source == "StatsBomb Open Data",
            D.Fixture.external_id == f"statsbomb-{token}",
        ))

        assert primary_fx is not None and sb_fx is not None
        assert primary_fx.league_id != sb_fx.league_id

        session.add_all([
            D.MatchStatistic(
                fixture_id=sb_fx.id,
                team_id=sb_fx.home_team_id,
                stats={"event_count": 1200, "shots_on_target": 6, "xg": 1.45},
                source="StatsBomb Open Data",
                fetched_at=now - timedelta(days=1),
            ),
            D.MatchStatistic(
                fixture_id=sb_fx.id,
                team_id=sb_fx.away_team_id,
                stats={"event_count": 1100, "shots_on_target": 4, "xg": 0.82},
                source="StatsBomb Open Data",
                fetched_at=now - timedelta(days=1),
            ),
        ])
        session.flush()

        # StatsBomb had not been fetched at this historical cutoff.
        earlier = S.finished_matches(
            session, primary_fx.league_id, as_of=now - timedelta(days=2)
        )
        earlier = next(x for x in earlier if x.home == home and x.away == away)
        assert earlier.hst == 9
        assert earlier.ast is None

        # At the current cutoff it fills the missing away shots only.
        current = S.finished_matches(
            session, primary_fx.league_id, as_of=now
        )
        current = next(x for x in current if x.home == home and x.away == away)
        assert current.hst == 9
        assert current.ast == 4

        # The match cannot be used to predict itself.
        at_kickoff = S.finished_matches(
            session, primary_fx.league_id, as_of=kickoff
        )
        assert not any(x.home == home and x.away == away for x in at_kickoff)
