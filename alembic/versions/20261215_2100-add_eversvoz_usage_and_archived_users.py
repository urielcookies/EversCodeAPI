"""add eversvoz usage and archived users

Revision ID: e2d7a4c81b53
Revises: 5b8e2d4f9a16
Create Date: 2026-12-15 21:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e2d7a4c81b53'
down_revision: Union[str, None] = '5b8e2d4f9a16'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('eversvoz_usage',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('clerk_user_id', sa.String(), nullable=False),
    sa.Column('email', sa.String(), nullable=False),
    sa.Column('tier_type', sa.String(), nullable=False),
    sa.Column('monthly_request_count', sa.Integer(), nullable=False),
    sa.Column('total_request_count', sa.Integer(), nullable=False),
    sa.Column('reset_monthly_requests_date', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('clerk_user_id'),
    sa.UniqueConstraint('email')
    )
    op.create_table('eversvoz_archived_users',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('email', sa.String(), nullable=False),
    sa.Column('phone', sa.String(), nullable=True),
    sa.Column('tier_type', sa.String(), nullable=False),
    sa.Column('monthly_request_count', sa.Integer(), nullable=False),
    sa.Column('total_request_count', sa.Integer(), nullable=False),
    sa.Column('reset_monthly_requests_date', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('email')
    )


def downgrade() -> None:
    op.drop_table('eversvoz_archived_users')
    op.drop_table('eversvoz_usage')
