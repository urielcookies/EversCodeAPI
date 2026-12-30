"""add ghost job screening

Revision ID: f26c9d4b81e7
Revises: d41b7c0e93a5
Create Date: 2026-12-30 20:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'f26c9d4b81e7'
down_revision: Union[str, None] = 'd41b7c0e93a5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'everapply_job_postings',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('company_key', sa.String(), nullable=False),
        sa.Column('title_key', sa.String(), nullable=False),
        sa.Column('source', sa.String(), nullable=False),
        sa.Column('source_url', sa.String(), nullable=False, unique=True),
        sa.Column('posted_at', sa.DateTime(), nullable=False),
        sa.Column('ghost_reasons', postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column('not_ghost', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_everapply_job_postings_company_title', 'everapply_job_postings', ['company_key', 'title_key'])
    op.add_column('everapply_jobs', sa.Column('ghost_reasons', postgresql.JSONB(none_as_null=True), nullable=True))
    op.add_column('everapply_jobs', sa.Column('suggest_block', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('everapply_jobmatches', sa.Column('not_ghost', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column('everapply_jobmatches', 'not_ghost')
    op.drop_column('everapply_jobs', 'suggest_block')
    op.drop_column('everapply_jobs', 'ghost_reasons')
    op.drop_index('ix_everapply_job_postings_company_title', table_name='everapply_job_postings')
    op.drop_table('everapply_job_postings')
