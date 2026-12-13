"""add usage snapshots for the daily usage report

One row per daily report: Apify spend so far this billing cycle and the DeepSeek
balance. Neither provider reports spend for an arbitrary day, so the report derives
"spent today" from the change since the previous snapshot.

Revision ID: f2d8a6c41b97
Revises: e7b3c2a18f04
Create Date: 2026-12-13 20:00:00.000000+00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'f2d8a6c41b97'
down_revision: Union[str, None] = 'e7b3c2a18f04'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'everapply_usage_snapshots',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('apify_cycle_usage_usd', sa.Float(), nullable=True),
        sa.Column('deepseek_balance_usd', sa.Float(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table('everapply_usage_snapshots')
