"""Mo Picks database: migration 0011 is additive (no data lost) and picks are tamper-proof.

MO_MASTER_PLAN.md 5.2 (tables), 6.5 (a pick cannot be modified after creation; the API half
of 6.5 is added in phase 2 together with the API).
"""
from datetime import datetime, timedelta, timezone

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import DatabaseError, IntegrityError

from football_hunter.config import get_settings
from football_hunter.db import models as D
from football_hunter.db.session import session_scope

NOW = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)


def _alembic(tmp_path, monkeypatch, name="m.db"):
    url = f"sqlite:///{tmp_path / name}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    return Config("alembic.ini"), url


def _seed_fixture(session) -> D.Fixture:
    home, away = D.Team(name="Ajax", normalized_name="ajax"), D.Team(name="PSV", normalized_name="psv")
    session.add_all([home, away])
    session.flush()
    fx = D.Fixture(source="test", external_id="1", home_team_id=home.id, away_team_id=away.id,
                   kickoff=NOW + timedelta(hours=3))
    session.add(fx)
    session.flush()
    return fx


def _pick(fixture_id: int, **over) -> D.Pick:
    values = dict(fixture_id=fixture_id, market="1X2", selection="home", odds_taken=2.10, bookmaker="Bet365",
                  p_final=0.50, ev=0.05, edge=0.0238, strength=66.0, tier="silver", stake_suggested=11.36,
                  model_version="core-1", created_at=NOW)
    values.update(over)
    return D.Pick(**values)


# ------------------------------------------------------------------------------------------- migration


def test_fresh_database_migrates_to_mo_picks_schema(tmp_path, monkeypatch):
    config, url = _alembic(tmp_path, monkeypatch)
    command.upgrade(config, "head")
    engine = create_engine(url)
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    assert {"picks", "pick_results", "user_bets", "settings"} <= tables
    assert "is_closing" in {c["name"] for c in insp.get_columns("odds_history")}
    assert {"p_pinnacle", "p_model", "p_elo"} <= {c["name"] for c in insp.get_columns("predictions")}
    with engine.connect() as conn:
        triggers = {r[0] for r in conn.execute(text("SELECT name FROM sqlite_master WHERE type='trigger'"))}
    assert {"picks_no_update", "picks_no_delete"} <= triggers
    engine.dispose()


def test_migration_keeps_every_existing_row(tmp_path, monkeypatch):
    config, url = _alembic(tmp_path, monkeypatch)
    command.upgrade(config, "0010")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO teams (id, name, normalized_name, elo) VALUES (1,'Ajax','ajax',1500),"
                          " (2,'PSV','psv',1500)"))
        conn.execute(text("INSERT INTO bookmakers (id, name) VALUES (1, 'Pinnacle')"))
        conn.execute(text("INSERT INTO fixtures (id, source, external_id, home_team_id, away_team_id, kickoff, status,"
                          " fetched_at) VALUES (1,'t','x',1,2,'2026-12-09 18:00:00','SCHEDULED','2026-12-09 10:00:00')"))
        conn.execute(text("INSERT INTO odds_history (fixture_id, bookmaker_id, market, selection, odds, is_opening,"
                          " source, captured_at) VALUES (1,1,'1X2','home',2.05,1,'t','2026-12-09 10:00:00')"))
        conn.execute(text("INSERT INTO predictions (fixture_id, market, selection, probability, model_version,"
                          " created_at) VALUES (1,'1X2','home',0.48,'v1','2026-12-09 10:00:00')"))
    before = _counts(engine)
    engine.dispose()

    command.upgrade(config, "head")

    engine = create_engine(url)
    assert _counts(engine) == before
    with engine.connect() as conn:
        row = conn.execute(text("SELECT odds, is_opening, is_closing FROM odds_history")).one()
        assert row == (2.05, 1, 0)
        pred = conn.execute(text("SELECT probability, p_pinnacle, p_model, p_elo FROM predictions")).one()
        assert pred == (0.48, None, None, None)
    engine.dispose()


def _counts(engine) -> dict:
    with engine.connect() as conn:
        return {t: conn.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar_one()
                for t in ("teams", "bookmakers", "fixtures", "odds_history", "predictions")}


def test_migration_downgrades_cleanly_and_upgrades_again(tmp_path, monkeypatch):
    config, url = _alembic(tmp_path, monkeypatch)
    command.upgrade(config, "head")
    command.downgrade(config, "0010")
    engine = create_engine(url)
    insp = inspect(engine)
    assert "picks" not in insp.get_table_names()
    assert "is_closing" not in {c["name"] for c in insp.get_columns("odds_history")}
    engine.dispose()
    command.upgrade(config, "head")


# ------------------------------------------------------------------------------------------- immutability


def test_pick_can_be_created_and_read():
    with session_scope() as s:
        fx = _seed_fixture(s)
        s.add(_pick(fx.id))
    with session_scope() as s:
        p = s.query(D.Pick).one()
        assert (p.market, p.selection, p.odds_taken, p.tier) == ("1X2", "home", 2.10, "silver")
        assert p.low_confidence is False


def test_orm_refuses_to_update_a_pick():
    with session_scope() as s:
        s.add(_pick(_seed_fixture(s).id))
    with pytest.raises(D.PickImmutableError):
        with session_scope() as s:
            s.query(D.Pick).one().odds_taken = 3.50
    with session_scope() as s:
        assert s.query(D.Pick).one().odds_taken == 2.10


def test_orm_refuses_to_delete_a_pick():
    with session_scope() as s:
        s.add(_pick(_seed_fixture(s).id))
    with pytest.raises(D.PickImmutableError):
        with session_scope() as s:
            s.delete(s.query(D.Pick).one())
    with session_scope() as s:
        assert s.query(D.Pick).count() == 1


@pytest.mark.parametrize("sql", ["UPDATE picks SET odds_taken = 9.99", "UPDATE picks SET tier = 'gold'",
                                 "DELETE FROM picks"])
def test_database_refuses_raw_sql_tampering(sql):
    with session_scope() as s:
        s.add(_pick(_seed_fixture(s).id))
    with pytest.raises(DatabaseError, match="immutable"):
        with session_scope() as s:
            s.execute(text(sql))
    with session_scope() as s:
        p = s.query(D.Pick).one()
        assert (p.odds_taken, p.tier) == (2.10, "silver")


def test_database_refuses_tampering_after_alembic_migration_too(tmp_path, monkeypatch):
    config, url = _alembic(tmp_path, monkeypatch, "trig.db")
    command.upgrade(config, "head")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO teams (id, name, normalized_name, elo) VALUES (1,'A','a',1500),(2,'B','b',1500)"))
        conn.execute(text("INSERT INTO fixtures (id, source, external_id, home_team_id, away_team_id, kickoff, status,"
                          " fetched_at) VALUES (1,'t','x',1,2,'2026-12-09 18:00:00','SCHEDULED','2026-12-09 10:00:00')"))
        conn.execute(text("INSERT INTO picks (fixture_id, market, selection, odds_taken, bookmaker, p_final, ev, edge,"
                          " strength, tier, stake_suggested, model_version, created_at) VALUES"
                          " (1,'1X2','home',2.1,'Bet365',0.5,0.05,0.02,66,'silver',11.36,'core-1','2026-12-09')"))
    for sql in ("UPDATE picks SET odds_taken = 5", "DELETE FROM picks"):
        with pytest.raises(DatabaseError, match="immutable"):
            with engine.begin() as conn:
                conn.execute(text(sql))
    engine.dispose()


def test_same_selection_cannot_be_picked_twice():
    with session_scope() as s:
        s.add(_pick(_seed_fixture(s).id))
    with pytest.raises(IntegrityError):
        with session_scope() as s:
            fx_id = s.query(D.Fixture).one().id
            s.add(_pick(fx_id, odds_taken=2.30))


@pytest.mark.parametrize("over", [{"odds_taken": 1.0}, {"strength": 101.0}, {"strength": -1.0}])
def test_check_constraints_reject_impossible_picks(over):
    with pytest.raises(IntegrityError):
        with session_scope() as s:
            s.add(_pick(_seed_fixture(s).id, **over))


# ------------------------------------------------------------------------------------------- results / bets / settings


def test_results_bets_and_settings_are_stored_separately_from_the_pick():
    with session_scope() as s:
        p = _pick(_seed_fixture(s).id)
        s.add(p)
        s.flush()
        s.add(D.PickResult(pick_id=p.id, result="win", profit_units=1.10, closing_odds=1.95, clv_pct=0.0769,
                           settled_at=NOW + timedelta(hours=5)))
        s.add(D.UserBet(pick_id=p.id, stake_actual=10.0, odds_actual=2.08, placed_at=NOW))
        s.add(D.AppSetting(key="bankroll", value="1000"))
    with session_scope() as s:
        assert s.query(D.PickResult).one().result == "win"
        assert s.query(D.UserBet).one().odds_actual == 2.08
        assert s.get(D.AppSetting, "bankroll").value == "1000"
        assert s.query(D.Pick).one().odds_taken == 2.10  # untouched by settlement


def test_pick_result_rejects_unknown_outcome_and_double_settlement():
    with session_scope() as s:
        p = _pick(_seed_fixture(s).id)
        s.add(p)
        s.flush()
        pid = p.id
    with pytest.raises(IntegrityError):
        with session_scope() as s:
            s.add(D.PickResult(pick_id=pid, result="maybe", profit_units=0))
    with session_scope() as s:
        s.add(D.PickResult(pick_id=pid, result="loss", profit_units=-1))
    with pytest.raises(IntegrityError):
        with session_scope() as s:
            s.add(D.PickResult(pick_id=pid, result="win", profit_units=1.1))


def test_user_bet_rejects_non_positive_stake():
    with session_scope() as s:
        p = _pick(_seed_fixture(s).id)
        s.add(p)
        s.flush()
        pid = p.id
    with pytest.raises(IntegrityError):
        with session_scope() as s:
            s.add(D.UserBet(pick_id=pid, stake_actual=0, odds_actual=2.0))
