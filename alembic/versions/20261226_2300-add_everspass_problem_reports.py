"""add everspass problem reports

Revision ID: c3f8a1d56e92
Revises: b7d24e9a6c13
Create Date: 2026-12-26 23:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c3f8a1d56e92'
down_revision: Union[str, None] = 'b7d24e9a6c13'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'everspass_problem_reports',
        sa.Column('id', sa.String(length=15), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('often', sa.String(), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('email', sa.String(), nullable=False),
        sa.Column('device', sa.Text(), nullable=False),
        sa.Column('address_hash', sa.String(), nullable=True),
        sa.Column('browser_hash', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_everspass_problem_reports_created_at', 'everspass_problem_reports', ['created_at'])


def downgrade() -> None:
    op.drop_index('ix_everspass_problem_reports_created_at', table_name='everspass_problem_reports')
    op.drop_table('everspass_problem_reports')
