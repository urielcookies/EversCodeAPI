"""add automated match status and exported_at

Revision ID: a7c3e91f4d28
Revises: e2d7a4c81b53
Create Date: 2026-12-18 12:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a7c3e91f4d28'
down_revision: Union[str, None] = 'e2d7a4c81b53'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Postgres won't use a new enum value inside the transaction that added it, so it's
    # committed on its own
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE matchstatus ADD VALUE IF NOT EXISTS 'AUTOMATED'")
    op.add_column('everapply_jobmatches', sa.Column('exported_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column('everapply_jobmatches', 'exported_at')
    # Postgres can't drop an enum value, so AUTOMATED stays in the type; its matches go back
    # to saved so nothing holds a status the old code doesn't know
    op.execute("UPDATE everapply_jobmatches SET status = 'SAVED' WHERE status = 'AUTOMATED'")
