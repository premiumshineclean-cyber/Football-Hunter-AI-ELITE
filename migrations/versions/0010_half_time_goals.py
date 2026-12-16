"""Half-time score, so each half can be modelled separately.

Revision ID: 0010
Revises: 0009
"""
from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

COLUMNS = ("home_half_goals", "away_half_goals")


def upgrade() -> None:
    with op.batch_alter_table("fixtures") as batch:
        for name in COLUMNS:
            batch.add_column(sa.Column(name, sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("fixtures") as batch:
        for name in reversed(COLUMNS):
            batch.drop_column(name)
