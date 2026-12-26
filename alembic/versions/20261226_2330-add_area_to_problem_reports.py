"""add area to problem reports

Revision ID: d41b7c0e93a5
Revises: c3f8a1d56e92
Create Date: 2026-12-26 23:30:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd41b7c0e93a5'
down_revision: Union[str, None] = 'c3f8a1d56e92'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Reports from before this only came from the video editor
    op.add_column('everspass_problem_reports', sa.Column('area', sa.String(), nullable=False, server_default='video'))


def downgrade() -> None:
    op.drop_column('everspass_problem_reports', 'area')
