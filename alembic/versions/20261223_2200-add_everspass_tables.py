"""add everspass sessions and photos

Revision ID: c4a9f1e27d38
Revises: a7c3e91f4d28
Create Date: 2026-12-23 22:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c4a9f1e27d38'
down_revision: Union[str, None] = 'a7c3e91f4d28'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('everspass_sessions',
    sa.Column('id', sa.String(length=15), nullable=False),
    sa.Column('device_id', sa.String(), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('total_photos', sa.Integer(), nullable=False),
    sa.Column('total_photos_bytes', sa.BigInteger(), nullable=False),
    sa.Column('quota_bytes_used', sa.BigInteger(), nullable=False),
    sa.Column('short_code_viewer', sa.String(), nullable=True),
    sa.Column('short_code_editor', sa.String(), nullable=True),
    sa.Column('short_code_owner', sa.String(), nullable=True),
    sa.Column('full_url_viewer', sa.Text(), nullable=True),
    sa.Column('full_url_editor', sa.Text(), nullable=True),
    sa.Column('full_url_owner', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('short_code_viewer'),
    sa.UniqueConstraint('short_code_editor'),
    sa.UniqueConstraint('short_code_owner')
    )
    op.create_index('ix_everspass_sessions_device_id', 'everspass_sessions', ['device_id'])
    op.create_index('ix_everspass_sessions_expires_at', 'everspass_sessions', ['expires_at'])
    op.create_table('everspass_photos',
    sa.Column('id', sa.String(length=15), nullable=False),
    sa.Column('session_id', sa.String(length=15), nullable=False),
    sa.Column('original_filename', sa.String(), nullable=False),
    sa.Column('size', sa.BigInteger(), nullable=False),
    sa.Column('media_type', sa.String(), nullable=False),
    sa.Column('likes', sa.Integer(), nullable=False),
    sa.Column('file_key', sa.String(), nullable=False),
    sa.Column('thumb_420_key', sa.String(), nullable=True),
    sa.Column('thumb_800_key', sa.String(), nullable=True),
    sa.Column('thumb_1200_key', sa.String(), nullable=True),
    sa.Column('poster_key', sa.String(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['everspass_sessions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('session_id', 'original_filename', name='uq_everspass_photos_session_filename')
    )


def downgrade() -> None:
    op.drop_table('everspass_photos')
    op.drop_index('ix_everspass_sessions_expires_at', table_name='everspass_sessions')
    op.drop_index('ix_everspass_sessions_device_id', table_name='everspass_sessions')
    op.drop_table('everspass_sessions')
