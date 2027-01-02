"""add when a match's status changed, and allow one match per user and job

Revision ID: c95f3e7a20d4
Revises: b84e2d6f19c3
Create Date: 2027-01-02 09:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c95f3e7a20d4'
down_revision: Union[str, None] = 'b84e2d6f19c3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Existing matches count from today, so nothing already saved is deleted right away
    op.add_column('everapply_jobmatches', sa.Column(
        'status_changed_at', sa.DateTime(), nullable=False, server_default=sa.text("(now() at time zone 'utc')"),
    ))
    # Of any duplicates, keep the one the user got furthest with
    op.execute("""
        DELETE FROM everapply_jobmatches WHERE id IN (
            SELECT id FROM (
                SELECT id, row_number() OVER (
                    PARTITION BY user_id, job_id
                    ORDER BY array_position(
                        ARRAY['applied', 'saved', 'automated', 'dismissed', 'new'], lower(status::text)
                    ), created_at, id
                ) AS place
                FROM everapply_jobmatches
            ) ranked WHERE place > 1
        )
    """)
    op.create_unique_constraint('uq_everapply_jobmatches_user_job', 'everapply_jobmatches', ['user_id', 'job_id'])


def downgrade() -> None:
    op.drop_constraint('uq_everapply_jobmatches_user_job', 'everapply_jobmatches', type_='unique')
    op.drop_column('everapply_jobmatches', 'status_changed_at')
