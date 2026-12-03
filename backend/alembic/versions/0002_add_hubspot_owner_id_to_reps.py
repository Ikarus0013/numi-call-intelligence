"""add hubspot_owner_id to reps

Revision ID: 0002
Revises: 0001
Create Date: 2026-05-11

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("reps", sa.Column("hubspot_owner_id", sa.VARCHAR, nullable=True))
    op.create_index("ix_reps_hubspot_owner_id", "reps", ["hubspot_owner_id"])


def downgrade() -> None:
    op.drop_index("ix_reps_hubspot_owner_id", table_name="reps")
    op.drop_column("reps", "hubspot_owner_id")
