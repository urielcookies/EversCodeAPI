"""drop usage snapshots

The usage report now reads Apify's per-day usage API and estimates DeepSeek spend from
jobs scored, so it no longer stores anything between reports.

Revision ID: a9c3e7d2f510
Revises: f2d8a6c41b97
Create Date: 2026-12-14 01:00:00.000000+00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'a9c3e7d2f510'
down_revision: Union[str, None] = 'f2d8a6c41b97'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_table('everapply_usage_snapshots')


def downgrade() -> None:
    op.create_table(
        'everapply_usage_snapshots',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('apify_cycle_usage_usd', sa.Float(), nullable=True),
        sa.Column('deepseek_balance_usd', sa.Float(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
    )
