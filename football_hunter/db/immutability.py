"""Database-level write protection for the ``picks`` table (MO_MASTER_PLAN.md 6.5).

A pick is recorded before the match and must never change or disappear afterwards. The
ORM refuses updates/deletes (see models.py), and these triggers make the database itself
refuse them too, so raw SQL or another client cannot rewrite history either.

Used both by the Alembic migration (0011) and by ``Base.metadata.create_all`` (tests and
fresh SQLite files), so every way of creating the table gets the same protection.
"""
from __future__ import annotations

from sqlalchemy.engine import Connection

MESSAGE = "picks are immutable: a pick cannot be changed or deleted after it is created"

SQLITE = [
    f"CREATE TRIGGER IF NOT EXISTS picks_no_update BEFORE UPDATE ON picks "
    f"BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END",
    f"CREATE TRIGGER IF NOT EXISTS picks_no_delete BEFORE DELETE ON picks "
    f"BEGIN SELECT RAISE(ABORT, '{MESSAGE}'); END",
]

POSTGRES = [
    "CREATE OR REPLACE FUNCTION picks_immutable() RETURNS trigger LANGUAGE plpgsql AS $$ "
    f"BEGIN RAISE EXCEPTION '{MESSAGE}'; END; $$",
    "DROP TRIGGER IF EXISTS picks_no_update ON picks",
    "CREATE TRIGGER picks_no_update BEFORE UPDATE ON picks FOR EACH ROW EXECUTE FUNCTION picks_immutable()",
    "DROP TRIGGER IF EXISTS picks_no_delete ON picks",
    "CREATE TRIGGER picks_no_delete BEFORE DELETE ON picks FOR EACH ROW EXECUTE FUNCTION picks_immutable()",
]

DROP_SQLITE = ["DROP TRIGGER IF EXISTS picks_no_update", "DROP TRIGGER IF EXISTS picks_no_delete"]
DROP_POSTGRES = ["DROP TRIGGER IF EXISTS picks_no_update ON picks", "DROP TRIGGER IF EXISTS picks_no_delete ON picks",
                 "DROP FUNCTION IF EXISTS picks_immutable()"]


def statements(dialect: str, drop: bool = False) -> list[str]:
    if dialect == "sqlite":
        return DROP_SQLITE if drop else SQLITE
    if dialect == "postgresql":
        return DROP_POSTGRES if drop else POSTGRES
    return []


def install(connection: Connection) -> None:
    for sql in statements(connection.dialect.name):
        connection.exec_driver_sql(sql)


def remove(connection: Connection) -> None:
    for sql in statements(connection.dialect.name, drop=True):
        connection.exec_driver_sql(sql)
