"""Database engine and short-lived, serialized SQLAlchemy sessions."""
from contextlib import contextmanager
from threading import RLock

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from football_hunter.config import get_settings
from football_hunter.db.models import Base

_engine = None
_Session = None
# SQLite permits one writer at a time. Serialize in-process transactions and let
# SQLite wait for brief external/process-level contention instead of failing fast.
_session_lock = RLock()


def init_db(url: str | None = None, create_all: bool = False):
    global _engine, _Session
    database_url = url or get_settings().sync_database_url
    connect_args = {"timeout": 30, "check_same_thread": False} if database_url.startswith("sqlite") else {}
    _engine = create_engine(
        database_url,
        pool_pre_ping=True,
        connect_args=connect_args,
    )
    if database_url.startswith("sqlite"):
        @event.listens_for(_engine, "connect")
        def _configure_sqlite(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    _Session = sessionmaker(_engine, expire_on_commit=False)
    if create_all:
        Base.metadata.create_all(_engine)
    return _engine


@contextmanager
def session_scope():
    if _Session is None:
        init_db()
    # Keep each synchronous DB unit-of-work atomic within this process.
    with _session_lock:
        session = _Session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
