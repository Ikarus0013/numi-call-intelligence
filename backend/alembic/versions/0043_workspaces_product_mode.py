"""workspaces.product_mode (NUM-1100)

SProj3 / NUM-1057 §11 workstream A. A workspace is either the sales-coaching
product ('sales', the default and every existing row) or the dedicated
meeting-assistant product ('meeting'). The frontend keys the (meet) shell —
minimal sidebar, no sales chrome, no paywall — off this flag via /auth/v2/me.

Additive only — a single VARCHAR column with a server default of 'sales', so
existing rows backfill to 'sales' and no rewrite is needed. Provisioning a
meeting-assistant account is a one-line UPDATE.

Revision ID: 0043
Revises: 0042
Create Date: 2026-07-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column(
            "product_mode",
            sa.VARCHAR,
            nullable=False,
            server_default="sales",
        ),
    )


def downgrade() -> None:
    op.drop_column("workspaces", "product_mode")
