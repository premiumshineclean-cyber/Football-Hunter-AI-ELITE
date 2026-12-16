"""Audited track record of the selections the bot publishes.

Revision ID: 0006
Revises: 0005
"""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tracked_picks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fixture_id", sa.Integer(), sa.ForeignKey("fixtures.id"), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("market", sa.String(length=32), nullable=False),
        sa.Column("selection", sa.String(length=32), nullable=False),
        sa.Column("label", sa.String(length=64), nullable=False),
        sa.Column("tier", sa.String(length=32), nullable=True),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("probability", sa.Float(), nullable=False),
        sa.Column("conservative", sa.Float(), nullable=False),
        sa.Column("price", sa.Float(), nullable=True),
        sa.Column("bookmaker", sa.String(length=64), nullable=True),
        sa.Column("conservative_ev", sa.Float(), nullable=True),
        sa.Column("market_probability", sa.Float(), nullable=True),
        sa.Column("kickoff", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False, server_default="pending"),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("home_goals", sa.Integer(), nullable=True),
        sa.Column("away_goals", sa.Integer(), nullable=True),
        sa.Column("profit", sa.Float(), nullable=True),
        sa.Column("closing_probability", sa.Float(), nullable=True),
        sa.Column("clv", sa.Float(), nullable=True),
        sa.Column("clv_source", sa.String(length=16), nullable=True),
        sa.UniqueConstraint("fixture_id", "market", "selection", name="uq_tracked_pick"),
    )
    op.create_index("ix_tracked_picks_fixture_id", "tracked_picks", ["fixture_id"])
    op.create_index("ix_tracked_picks_created_at", "tracked_picks", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_tracked_picks_created_at", table_name="tracked_picks")
    op.drop_index("ix_tracked_picks_fixture_id", table_name="tracked_picks")
    op.drop_table("tracked_picks")
