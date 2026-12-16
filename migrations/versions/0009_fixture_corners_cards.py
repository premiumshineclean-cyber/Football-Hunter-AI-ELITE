"""Corners, cards and fouls of finished matches (descriptive match statistics).

Revision ID: 0009
Revises: 0008
"""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

COLUMNS = ("home_corners", "away_corners", "home_yellows", "away_yellows",
           "home_reds", "away_reds", "home_fouls", "away_fouls")


def upgrade() -> None:
    with op.batch_alter_table("fixtures") as batch:
        for name in COLUMNS:
            batch.add_column(sa.Column(name, sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("fixtures") as batch:
        for name in reversed(COLUMNS):
            batch.drop_column(name)
