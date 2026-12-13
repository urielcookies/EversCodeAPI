"""add email alerts: users.email_alerts_enabled and jobmatches.emailed_at

email_alerts_enabled is off by default — alerts are opt-in from the Settings page.

emailed_at marks a match as already sent, so the digest never repeats a job. Existing
matches are backfilled to now, so turning alerts on sends only matches found from then
on, not the whole backlog.

Revision ID: e7b3c2a18f04
Revises: c4a1f7d90b52
Create Date: 2026-12-13 15:30:00.000000+00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e7b3c2a18f04'
down_revision: Union[str, None] = 'c4a1f7d90b52'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'everapply_users',
        sa.Column('email_alerts_enabled', sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column('everapply_jobmatches', sa.Column('emailed_at', sa.DateTime(), nullable=True))
    op.execute("UPDATE everapply_jobmatches SET emailed_at = now() AT TIME ZONE 'utc'")


def downgrade() -> None:
    op.drop_column('everapply_jobmatches', 'emailed_at')
    op.drop_column('everapply_users', 'email_alerts_enabled')
