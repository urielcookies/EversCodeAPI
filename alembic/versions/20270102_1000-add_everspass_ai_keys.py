"""add everspass ai keys

Revision ID: d2f7c04a9e61
Revises: c95f3e7a20d4
Create Date: 2027-01-02 10:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd2f7c04a9e61'
down_revision: Union[str, None] = 'c95f3e7a20d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'everspass_ai_keys',
        sa.Column('account_id', sa.String(), primary_key=True),
        sa.Column('encrypted_key', sa.LargeBinary(), nullable=False),
        sa.Column('key_end', sa.String(4), nullable=False),
        sa.Column('company', sa.String(), nullable=False),
        sa.Column('model', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('everspass_ai_keys')
