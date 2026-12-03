"""workspace.product_mode default 'sales' -> 'meeting' + one-off backfill (NUM-1520)

Part of the SALES_SURFACE_ENABLED kill switch (NUM-1513 plan, Ron-approved
2026-08-17): the meeting assistant is now the only signup destination, so

1. the `workspaces.product_mode` server_default flips from 'sales' to
   'meeting' — reseeded/demo workspaces created without an explicit mode land
   in the meeting shell, and
2. every EXISTING workspace (incl. Acme Demo) is backfilled to 'meeting'.

The backfill runs in the backend deploy, i.e. BEFORE the frontend redirect
ships, so no live session can be stranded mid-sales-onboarding in a redirect
loop. No data is deleted; a single workspace flips back to the sales app via
scripts/set_product_mode.py --mode sales (data downgrade is deliberately NOT
part of downgrade() — we cannot know which workspaces were 'sales' before).

Revision ID: 0065
Revises: 0064
Create Date: 2026-08-17
"""

import sqlalchemy as sa
from alembic import op

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "workspaces",
        "product_mode",
        existing_type=sa.VARCHAR(),
        existing_nullable=False,
        server_default="meeting",
    )
    op.execute("UPDATE workspaces SET product_mode = 'meeting' WHERE product_mode <> 'meeting'")


def downgrade() -> None:
    # Restores the old column default only. The backfill is not reversed:
    # pre-0065 per-workspace modes are unknowable here, and flipping everyone
    # back to 'sales' would be worse than leaving them in the meeting shell.
    op.alter_column(
        "workspaces",
        "product_mode",
        existing_type=sa.VARCHAR(),
        existing_nullable=False,
        server_default="sales",
    )
