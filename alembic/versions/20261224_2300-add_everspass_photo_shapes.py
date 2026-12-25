"""add everspass photo shapes

Revision ID: b7d24e9a6c13
Revises: e81b5d3c7f42
Create Date: 2026-12-24 23:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7d24e9a6c13'
down_revision: Union[str, None] = 'e81b5d3c7f42'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('everspass_photos', sa.Column('width', sa.Integer(), nullable=True))
    op.add_column('everspass_photos', sa.Column('height', sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column('everspass_photos', 'height')
    op.drop_column('everspass_photos', 'width')
