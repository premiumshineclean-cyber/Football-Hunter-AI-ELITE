"""Add detailed source synchronization health fields.

Revision ID: 0013
Revises: 0012
"""
from alembic import op
import sqlalchemy as sa

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "data_sources",
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "data_sources",
        sa.Column("last_status", sa.String(length=24), nullable=True),
    )
    op.add_column(
        "data_sources",
        sa.Column("last_fixture_count", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("data_sources", "last_fixture_count")
    op.drop_column("data_sources", "last_status")
    op.drop_column("data_sources", "last_attempt_at")
