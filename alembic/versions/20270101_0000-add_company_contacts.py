"""add company contacts

Revision ID: b84e2d6f19c3
Revises: e18b6d40c97f
Create Date: 2027-01-01 00:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'b84e2d6f19c3'
down_revision: Union[str, None] = 'e18b6d40c97f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'everapply_contact_lookups',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('user_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('everapply_users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('match_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('everapply_jobmatches.id', ondelete='CASCADE'), nullable=True, unique=True),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('message', sa.String(), nullable=True),
        sa.Column('job_details', postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column('result', postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column('started_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_everapply_contact_lookups_user_id', 'everapply_contact_lookups', ['user_id'])
    op.add_column('everapply_users', sa.Column('contact_lookups_count', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('everapply_users', sa.Column('contact_lookups_last_reset', sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column('everapply_users', 'contact_lookups_last_reset')
    op.drop_column('everapply_users', 'contact_lookups_count')
    op.drop_index('ix_everapply_contact_lookups_user_id', table_name='everapply_contact_lookups')
    op.drop_table('everapply_contact_lookups')
