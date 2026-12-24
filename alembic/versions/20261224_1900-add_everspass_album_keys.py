"""add everspass album keys

Revision ID: e81b5d3c7f42
Revises: c4a9f1e27d38
Create Date: 2026-12-24 19:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e81b5d3c7f42'
down_revision: Union[str, None] = 'c4a9f1e27d38'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Filled in by Postgres, so the version still running during a deploy can keep adding albums
NEW_KEY = sa.text("replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '')")


def upgrade() -> None:
    op.add_column('everspass_sessions', sa.Column('editor_key', sa.String(), server_default=NEW_KEY, nullable=False))
    op.add_column('everspass_sessions', sa.Column('owner_key', sa.String(), server_default=NEW_KEY, nullable=False))
    op.add_column('everspass_sessions', sa.Column('is_protected', sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade() -> None:
    op.drop_column('everspass_sessions', 'is_protected')
    op.drop_column('everspass_sessions', 'owner_key')
    op.drop_column('everspass_sessions', 'editor_key')
