"""Persist external model signals (e.g. ClubElo probabilities) per fixture.

Revision ID: 0005
Revises: 0004
"""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "external_signals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fixture_id", sa.Integer(), sa.ForeignKey("fixtures.id"), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("market", sa.String(length=32), nullable=False),
        sa.Column("selection", sa.String(length=32), nullable=False),
        sa.Column("probability", sa.Float(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("fixture_id", "source", "market", "selection", name="uq_external_signal"),
    )
    op.create_index("ix_external_signals_fixture_id", "external_signals", ["fixture_id"])


def downgrade() -> None:
    op.drop_index("ix_external_signals_fixture_id", table_name="external_signals")
    op.drop_table("external_signals")
