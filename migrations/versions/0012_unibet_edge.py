"""Unibet edge tables. Additive only: no existing column or row is touched.

* price_snapshots  timestamped Unibet NL and Pinnacle prices from OddsPapi
* unibet_bets      bets placed at Unibet NL, with CLV against Pinnacle's close

Revision ID: 0012
Revises: 0011
"""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "price_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("league", sa.String(length=16), nullable=True),
        sa.Column("tournament_id", sa.Integer(), nullable=True),
        sa.Column("kickoff", sa.DateTime(timezone=True), nullable=False),
        sa.Column("home", sa.String(length=128), nullable=False),
        sa.Column("away", sa.String(length=128), nullable=False),
        sa.Column("home_key", sa.String(length=128), nullable=False),
        sa.Column("away_key", sa.String(length=128), nullable=False),
        sa.Column("bookmaker", sa.String(length=64), nullable=False),
        sa.Column("market", sa.String(length=32), nullable=False),
        sa.Column("selection", sa.String(length=32), nullable=False),
        sa.Column("odds", sa.Float(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("bookmaker", "market", "selection", "home_key", "away_key", "kickoff",
                            "captured_at", name="uq_price_snapshot"),
        sa.CheckConstraint("odds > 1", name="ck_price_snapshot_odds"),
    )
    op.create_index("ix_price_snapshots_match", "price_snapshots", ["home_key", "away_key", "kickoff"])
    op.create_index("ix_price_snapshots_captured", "price_snapshots", ["captured_at"])

    op.create_table(
        "unibet_bets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("placed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("league", sa.String(length=16), nullable=True),
        sa.Column("kickoff", sa.DateTime(timezone=True), nullable=False),
        sa.Column("home", sa.String(length=128), nullable=False),
        sa.Column("away", sa.String(length=128), nullable=False),
        sa.Column("home_key", sa.String(length=128), nullable=False),
        sa.Column("away_key", sa.String(length=128), nullable=False),
        sa.Column("market", sa.String(length=32), nullable=False),
        sa.Column("selection", sa.String(length=32), nullable=False),
        sa.Column("odds_taken", sa.Float(), nullable=False),
        sa.Column("stake", sa.Float(), nullable=False),
        sa.Column("fair_prob_at_bet", sa.Float(), nullable=True),
        sa.Column("ev_at_bet", sa.Float(), nullable=True),
        sa.Column("close_source", sa.String(length=32), nullable=True),
        sa.Column("fair_close_prob", sa.Float(), nullable=True),
        sa.Column("clv", sa.Float(), nullable=True),
        sa.Column("result", sa.String(length=8), nullable=True),
        sa.Column("profit", sa.Float(), nullable=True),
        sa.CheckConstraint("odds_taken > 1", name="ck_unibet_bet_odds"),
        sa.CheckConstraint("stake > 0", name="ck_unibet_bet_stake"),
    )
    op.create_index("ix_unibet_bets_match", "unibet_bets", ["home_key", "away_key", "kickoff"])


def downgrade() -> None:
    op.drop_index("ix_unibet_bets_match", table_name="unibet_bets")
    op.drop_table("unibet_bets")
    op.drop_index("ix_price_snapshots_captured", table_name="price_snapshots")
    op.drop_index("ix_price_snapshots_match", table_name="price_snapshots")
    op.drop_table("price_snapshots")
