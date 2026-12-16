from alembic import context
from sqlalchemy import create_engine

from football_hunter.config import get_settings
from football_hunter.db.models import Base

target_metadata = Base.metadata
url = get_settings().sync_database_url


def run_migrations_online():
    engine = create_engine(url)
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    run_migrations_online()
