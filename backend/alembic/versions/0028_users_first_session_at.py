"""users.first_session_at (NUM-711)

NUM-423 §2 ``app_first_opened`` activation event needs an idempotency
gate so the event fires exactly once per rep. The single nullable
timestamp is stamped on the first authenticated session and read on
every subsequent session-mint to decide whether to emit.

Additive only — column is nullable with no server default, so existing
rows backfill to NULL. Reps who already have sessions in production
will get the event the next time they authenticate.

Revision ID: 0028
Revises: 0027
Create Date: 2026-06-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("first_session_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("users", "first_session_at")
