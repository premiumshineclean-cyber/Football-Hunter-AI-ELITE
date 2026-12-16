"""Widen users.telegram_id (now holding Discord snowflake IDs) to BigInteger.

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('users') as batch:
        batch.alter_column('telegram_id', existing_type=sa.Integer(), type_=sa.BigInteger(), existing_nullable=False)


def downgrade():
    with op.batch_alter_table('users') as batch:
        batch.alter_column('telegram_id', existing_type=sa.BigInteger(), type_=sa.Integer(), existing_nullable=False)
