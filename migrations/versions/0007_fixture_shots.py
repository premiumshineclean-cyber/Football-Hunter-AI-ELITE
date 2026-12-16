"""Shots and shots on target of finished matches (inputs of the scoring model).

Revision ID: 0007
Revises: 0006
"""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

COLUMNS = ("home_shots", "away_shots", "home_shots_target", "away_shots_target")


def upgrade() -> None:
    with op.batch_alter_table("fixtures") as batch:
        for name in COLUMNS:
            batch.add_column(sa.Column(name, sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("fixtures") as batch:
        for name in reversed(COLUMNS):
            batch.drop_column(name)
