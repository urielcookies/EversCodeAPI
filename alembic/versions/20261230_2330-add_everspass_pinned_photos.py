"""add everspass pinned photos

Revision ID: a93e5f07c2d6
Revises: f26c9d4b81e7
Create Date: 2026-12-30 23:30:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a93e5f07c2d6'
down_revision: Union[str, None] = 'f26c9d4b81e7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('everspass_photos', sa.Column('pinned_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('everspass_photos', 'pinned_at')
