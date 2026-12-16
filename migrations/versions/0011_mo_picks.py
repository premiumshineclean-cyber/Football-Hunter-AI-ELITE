"""Mo Picks tables (MO_MASTER_PLAN.md 5.2). Additive only: no existing column or row is touched.

* odds_history.is_closing         closing-line snapshot flag ("odds_snapshots" in the plan)
* predictions.p_pinnacle/p_model/p_elo  components of the final probability
* picks          immutable value picks (update/delete refused by database triggers)
* pick_results   settlement + CLV
* user_bets      what the user actually placed
* settings       key/value user settings

Revision ID: 0011
Revises: 0010
"""
from alembic import op
import sqlalchemy as sa

from football_hunter.db import immutability

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

PREDICTION_COLUMNS = ("p_pinnacle", "p_model", "p_elo")


def upgrade() -> None:
    with op.batch_alter_table("odds_history") as batch:
        batch.add_column(sa.Column("is_closing", sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table("predictions") as batch:
        for name in PREDICTION_COLUMNS:
            batch.add_column(sa.Column(name, sa.Float(), nullable=True))

    op.create_table(
        "picks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fixture_id", sa.Integer(), sa.ForeignKey("fixtures.id"), nullable=False),
        sa.Column("market", sa.String(length=32), nullable=False),
        sa.Column("selection", sa.String(length=32), nullable=False),
        sa.Column("odds_taken", sa.Float(), nullable=False),
        sa.Column("bookmaker", sa.String(length=64), nullable=False),
        sa.Column("p_final", sa.Float(), nullable=False),
        sa.Column("ev", sa.Float(), nullable=False),
        sa.Column("edge", sa.Float(), nullable=False),
        sa.Column("strength", sa.Float(), nullable=False),
        sa.Column("tier", sa.String(length=8), nullable=False),
        sa.Column("stake_suggested", sa.Float(), nullable=False),
        sa.Column("low_confidence", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("model_version", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("fixture_id", "market", "selection", name="uq_pick_selection"),
        sa.CheckConstraint("odds_taken > 1", name="ck_pick_odds"),
        sa.CheckConstraint("strength >= 0 AND strength <= 100", name="ck_pick_strength"),
    )
    op.create_index("ix_picks_fixture_id", "picks", ["fixture_id"])
    op.create_index("ix_picks_created_at", "picks", ["created_at"])
    immutability.install(op.get_bind())

    op.create_table(
        "pick_results",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("pick_id", sa.Integer(), sa.ForeignKey("picks.id"), nullable=False, unique=True),
        sa.Column("result", sa.String(length=8), nullable=False),
        sa.Column("profit_units", sa.Float(), nullable=False),
        sa.Column("closing_odds", sa.Float(), nullable=True),
        sa.Column("clv_pct", sa.Float(), nullable=True),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("result IN ('win', 'loss', 'push', 'void')", name="ck_pick_result"),
    )
    op.create_table(
        "user_bets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("pick_id", sa.Integer(), sa.ForeignKey("picks.id"), nullable=False),
        sa.Column("stake_actual", sa.Float(), nullable=False),
        sa.Column("odds_actual", sa.Float(), nullable=False),
        sa.Column("placed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("stake_actual > 0", name="ck_user_bet_stake"),
        sa.CheckConstraint("odds_actual > 1", name="ck_user_bet_odds"),
    )
    op.create_index("ix_user_bets_pick_id", "user_bets", ["pick_id"])
    op.create_table(
        "settings",
        sa.Column("key", sa.String(length=64), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("settings")
    op.drop_index("ix_user_bets_pick_id", table_name="user_bets")
    op.drop_table("user_bets")
    op.drop_table("pick_results")
    immutability.remove(op.get_bind())
    op.drop_index("ix_picks_created_at", table_name="picks")
    op.drop_index("ix_picks_fixture_id", table_name="picks")
    op.drop_table("picks")
    with op.batch_alter_table("predictions") as batch:
        for name in reversed(PREDICTION_COLUMNS):
            batch.drop_column(name)
    with op.batch_alter_table("odds_history") as batch:
        batch.drop_column("is_closing")
