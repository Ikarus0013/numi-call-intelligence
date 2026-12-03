"""desktop first-open stamp + free-month promo credit (NUM-1545)

Additive-only. Two idempotency stamps for the desktop-app funnel:

  * ``users.desktop_first_opened_at`` — set on the user's FIRST successful
    ``POST /api/auth/desktop/exchange``; gates the server-side
    ``desktop_app_first_opened`` PostHog event so a re-auth never dupes it.
  * ``workspaces.desktop_promo_free_month`` (+ ``_at``) — the free-month
    promo credit, stamped once per workspace on the first desktop sign-in.
    Flag + timestamp per the NUM-1543 spec; billing consumes it when paid
    plans launch.

No backfill: both start empty and fill organically as desktop users sign in.
Downgrade is a clean trio of DROP COLUMNs.

Revision ID: 0067
Revises: 0066
Create Date: 2026-08-19
"""

import sqlalchemy as sa
from alembic import op

revision = "0067"
down_revision = "0066"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("desktop_first_opened_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )
    op.add_column(
        "workspaces",
        sa.Column(
            "desktop_promo_free_month",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "workspaces",
        sa.Column(
            "desktop_promo_free_month_at", sa.TIMESTAMP(timezone=True), nullable=True
        ),
    )


def downgrade() -> None:
    op.drop_column("workspaces", "desktop_promo_free_month_at")
    op.drop_column("workspaces", "desktop_promo_free_month")
    op.drop_column("users", "desktop_first_opened_at")
