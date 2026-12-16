"""Sudden sharp price moves (steam alerts) and their audited outcome.

Revision ID: 0008
Revises: 0007
"""
from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "price_alerts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fixture_id", sa.Integer(), sa.ForeignKey("fixtures.id"), nullable=False),
        sa.Column("market", sa.String(length=32), nullable=False),
        sa.Column("selection", sa.String(length=32), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("book", sa.String(length=64), nullable=False),
        sa.Column("price_before", sa.Float(), nullable=False),
        sa.Column("price_now", sa.Float(), nullable=False),
        sa.Column("prob_before", sa.Float(), nullable=False),
        sa.Column("prob_now", sa.Float(), nullable=False),
        sa.Column("reference_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("moved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("best_price", sa.Float(), nullable=True),
        sa.Column("best_book", sa.String(length=64), nullable=True),
        sa.Column("kickoff", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("posted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.String(length=8), nullable=False, server_default="pending"),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("home_goals", sa.Integer(), nullable=True),
        sa.Column("away_goals", sa.Integer(), nullable=True),
        sa.Column("closing_probability", sa.Float(), nullable=True),
        sa.Column("clv_source", sa.String(length=16), nullable=True),
        sa.UniqueConstraint("fixture_id", "market", "selection", "level", name="uq_price_alert"),
    )
    op.create_index("ix_price_alerts_fixture_id", "price_alerts", ["fixture_id"])
    op.create_index("ix_price_alerts_created_at", "price_alerts", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_price_alerts_created_at", table_name="price_alerts")
    op.drop_index("ix_price_alerts_fixture_id", table_name="price_alerts")
    op.drop_table("price_alerts")
