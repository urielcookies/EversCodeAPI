"""add a daily count for the Playground AI tools

The application answers and job feedback boxes share one daily cap per user, reset at
midnight MT the same way custom_ats_count is.

Revision ID: 5b8e2d4f9a16
Revises: c4e1b7a92d3f
Create Date: 2026-12-15 02:30:00.000000+00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '5b8e2d4f9a16'
down_revision: Union[str, None] = 'c4e1b7a92d3f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('everapply_users', sa.Column('ai_tools_count', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('everapply_users', sa.Column('ai_tools_last_reset', sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column('everapply_users', 'ai_tools_last_reset')
    op.drop_column('everapply_users', 'ai_tools_count')
