from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect


def test_fresh_database_migrates_to_discord_identity_and_quota(tmp_path, monkeypatch):
    database_url = f"sqlite:///{tmp_path / 'migration.db'}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    from football_hunter.config import get_settings
    get_settings.cache_clear()

    config = Config("alembic.ini")
    command.upgrade(config, "head")

    engine = create_engine(database_url)
    inspector = inspect(engine)
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    assert "discord_id" in user_columns
    assert "telegram_id" not in user_columns
    assert "api_quota_usage" in inspector.get_table_names()
    assert "external_signals" in inspector.get_table_names()
    assert "tracked_picks" in inspector.get_table_names()
    fixture_columns = {column["name"] for column in inspector.get_columns("fixtures")}
    assert {"home_shots", "away_shots", "home_shots_target", "away_shots_target"} <= fixture_columns
    assert {"home_corners", "away_corners", "home_yellows", "away_yellows",
            "home_reds", "away_reds", "home_fouls", "away_fouls"} <= fixture_columns
    assert {"home_half_goals", "away_half_goals"} <= fixture_columns
    assert "price_alerts" in inspector.get_table_names()
    source_columns = {column["name"] for column in inspector.get_columns("data_sources")}
    assert {"last_attempt_at", "last_status", "last_fixture_count"} <= source_columns
    indexes = {index["name"] for index in inspector.get_indexes("users")}
    assert "ix_users_discord_id" in indexes
    assert "ix_users_telegram_id" not in indexes
    engine.dispose()
