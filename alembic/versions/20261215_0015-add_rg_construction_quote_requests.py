"""add rg construction quote requests

Revision ID: c4e1b7a92d3f
Revises: 807235936e0d
Create Date: 2026-12-15 00:15:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c4e1b7a92d3f'
down_revision: Union[str, None] = '807235936e0d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('rg_construction_quote_requests',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('phone', sa.String(), nullable=False),
    sa.Column('email', sa.String(), nullable=False),
    sa.Column('city', sa.String(), nullable=False),
    sa.Column('service', sa.String(), nullable=False),
    sa.Column('message', sa.Text(), nullable=False),
    sa.Column('ip_address', sa.String(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_rg_construction_quote_requests_ip_created', 'rg_construction_quote_requests', ['ip_address', 'created_at'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_rg_construction_quote_requests_ip_created', table_name='rg_construction_quote_requests')
    op.drop_table('rg_construction_quote_requests')
