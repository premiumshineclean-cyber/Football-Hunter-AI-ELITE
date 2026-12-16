"""Rename the legacy user identifier column to Discord terminology.

The original migration history remains immutable for existing installations.
This revision renames the live column and index without dropping user records.
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("ix_users_telegram_id", table_name="users")
    op.execute("ALTER TABLE users RENAME COLUMN telegram_id TO discord_id")
    op.create_index("ix_users_discord_id", "users", ["discord_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_users_discord_id", table_name="users")
    op.execute("ALTER TABLE users RENAME COLUMN discord_id TO telegram_id")
    op.create_index("ix_users_telegram_id", "users", ["telegram_id"], unique=True)
