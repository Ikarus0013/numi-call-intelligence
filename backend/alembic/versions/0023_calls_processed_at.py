"""calls.processed_at idempotency column (NUM-670)

Adds a single nullable timestamp column to ``calls`` so the quota
counter increment in the call-processing service is idempotent across
retries — the live counter UPDATE only runs when the row's
``processed_at`` is still NULL (NUM-405 §1 "Counter increment").

Additive only.

Revision ID: 0023
Revises: 0022
Create Date: 2026-06-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "calls",
        sa.Column("processed_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("calls", "processed_at")
