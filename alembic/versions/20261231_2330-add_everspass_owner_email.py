"""add everspass owner email

Revision ID: e18b6d40c97f
Revises: c5d8a1f47b30
Create Date: 2026-12-31 23:30:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e18b6d40c97f'
down_revision: Union[str, None] = 'c5d8a1f47b30'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('everspass_sessions', sa.Column('owner_email', sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column('everspass_sessions', 'owner_email')
