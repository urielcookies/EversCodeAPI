"""add everspass reminders

Revision ID: c5d8a1f47b30
Revises: a93e5f07c2d6
Create Date: 2026-12-31 01:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c5d8a1f47b30'
down_revision: Union[str, None] = 'a93e5f07c2d6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('everspass_sessions', sa.Column('language', sa.String(length=2), nullable=True))
    op.add_column('everspass_sessions', sa.Column('reminded_for', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('everspass_sessions', 'reminded_for')
    op.drop_column('everspass_sessions', 'language')
