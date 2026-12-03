"""workspaces.activated_at + first_coaching_viewed_at (NUM-693)

NUM-423 §2 activation event fires exactly once per workspace when both
`call_processed` AND `coaching_result_viewed` have occurred. Two nullable
timestamps make the detection deterministic:

* ``first_coaching_viewed_at`` — stamped when GET /calls/{id} returns a
  non-null coaching block for the first time.
* ``activated_at`` — stamped when both signals are present.

Additive only — both columns are nullable with no server defaults, so
existing rows backfill to NULL and no rewrite is needed.

Revision ID: 0027
Revises: 0026
Create Date: 2026-06-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column("activated_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )
    op.add_column(
        "workspaces",
        sa.Column(
            "first_coaching_viewed_at",
            sa.TIMESTAMP(timezone=True),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("workspaces", "first_coaching_viewed_at")
    op.drop_column("workspaces", "activated_at")
