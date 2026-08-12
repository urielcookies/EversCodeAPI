"""rename preferences.remote_type to work_type

The preference gained a fourth value, "all", which is not a type of remoteness — so the
key was renamed to match what the UI has always called it ("Work type"). This also
disambiguates it from everapply_jobs.remote_type, which is a different thing: a job's
actual arrangement, only ever remote/hybrid/onsite.

JSONB key rename only. No schema change, and the jobs table and the `remotetype`
Postgres enum are untouched.

Revision ID: c4a1f7d90b52
Revises: 97e08b56b3e0
Create Date: 2026-08-11 22:10:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c4a1f7d90b52'
down_revision: Union[str, None] = '97e08b56b3e0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE everapply_users
        SET preferences = (preferences - 'remote_type')
            || jsonb_build_object('work_type', preferences -> 'remote_type')
        WHERE preferences ? 'remote_type'
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE everapply_users
        SET preferences = (preferences - 'work_type')
            || jsonb_build_object('remote_type', preferences -> 'work_type')
        WHERE preferences ? 'work_type'
        """
    )
