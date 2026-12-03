"""workspaces paywall event tracking columns (NUM-712)

Four nullable columns supporting the §4 paywall [S] events:

* ``paywall_triggered_at`` — stamped on the first 402 from
  /api/calls/upload so retries don't re-fire the ``paywall_triggered``
  event. Idempotency guard mirrors the ``paywall_unlocked_at`` pattern.
* ``last_quota_state`` — last computed gating state for this workspace
  ('allowed' / 'gated'). Used to detect transitions and fire
  ``quota_checked`` only on state change (NUM-423 spec).
* ``loi_signed_at`` — stamped by the LOI admin CLI when a workspace
  signs a Letter of Intent. Drives the ``loi_signed`` event.
* ``loi_doc_url`` — URL of the signed LOI document, surfaced as the
  ``loi_doc_url`` prop on the event.

Additive only — all columns nullable with no server default, so existing
rows backfill to NULL and no rewrite is needed.

Revision ID: 0029
Revises: 0028
Create Date: 2026-06-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0029"
# Chains from 0028 (users.first_session_at, NUM-711 PR2 — merged in #97).
# PR2 added 0027 (workspaces.activated_at + first_coaching_viewed_at) and
# 0028; this migration sits cleanly on top.
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column(
            "paywall_triggered_at",
            sa.TIMESTAMP(timezone=True),
            nullable=True,
        ),
    )
    op.add_column(
        "workspaces",
        sa.Column("last_quota_state", sa.VARCHAR(), nullable=True),
    )
    op.add_column(
        "workspaces",
        sa.Column(
            "loi_signed_at",
            sa.TIMESTAMP(timezone=True),
            nullable=True,
        ),
    )
    op.add_column(
        "workspaces",
        sa.Column("loi_doc_url", sa.VARCHAR(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("workspaces", "loi_doc_url")
    op.drop_column("workspaces", "loi_signed_at")
    op.drop_column("workspaces", "last_quota_state")
    op.drop_column("workspaces", "paywall_triggered_at")
