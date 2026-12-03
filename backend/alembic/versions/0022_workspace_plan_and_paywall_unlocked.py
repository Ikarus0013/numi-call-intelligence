"""workspace plan enum + paywall_unlocked_at + counter backfill (NUM-669)

Closes the data-model gap from the NUM-405 free-tier counter plan §1.
Earlier migrations (0014, 0020) already created ``workspaces``,
``workspaces.calls_processed`` / ``workspaces.first_call_at``,
``calls.workspace_id``, and ``users.active_workspace_id``. This
migration adds the two remaining columns the quota service needs and
performs the one-time backfill of the counter fields from existing
processed call rows.

Changes:

- ``workspaces.plan`` (NOT NULL enum 'free'|'pilot', server_default
  'free'): which tier the workspace is on. ``pilot`` is set manually
  after an LOI is signed; no billing wiring yet (NUM-405 §1).
- ``workspaces.paywall_unlocked_at`` (timestamptz, nullable): stamped
  by the Cal.com webhook when ``meeting_booked`` fires (NUM-671).
- One-time backfill of ``workspaces.calls_processed`` to the count of
  ``calls`` rows in status ``done`` per workspace.
- One-time backfill of ``workspaces.first_call_at`` to the earliest
  ``created_at`` of any ``done`` call per workspace.

Additive only — no destructive changes; existing rows keep their
0014/0020 defaults until the backfill UPDATE replaces them.

Revision ID: 0022
Revises: 0021
Create Date: 2026-06-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


WORKSPACE_PLAN_ENUM = sa.Enum("free", "pilot", name="workspaceplan")


def upgrade() -> None:
    bind = op.get_bind()

    WORKSPACE_PLAN_ENUM.create(bind, checkfirst=True)

    op.add_column(
        "workspaces",
        sa.Column(
            "plan",
            WORKSPACE_PLAN_ENUM,
            nullable=False,
            server_default="free",
        ),
    )
    op.add_column(
        "workspaces",
        sa.Column(
            "paywall_unlocked_at",
            sa.TIMESTAMP(timezone=True),
            nullable=True,
        ),
    )

    backfill_counter_columns(bind)


def backfill_counter_columns(bind) -> None:
    """One-time backfill of workspaces.calls_processed and first_call_at.

    Counts ``calls`` rows in status ``done`` per workspace and stamps
    ``first_call_at`` from the earliest such call. Workspaces with no
    processed calls keep ``calls_processed = 0`` and
    ``first_call_at = NULL`` from the 0020 defaults. Idempotent: each
    UPDATE is a deterministic aggregate over current rows.
    """
    bind.execute(
        sa.text(
            """
            UPDATE workspaces w
            SET calls_processed = sub.cnt,
                first_call_at = COALESCE(w.first_call_at, sub.earliest)
            FROM (
                SELECT workspace_id,
                       COUNT(*) AS cnt,
                       MIN(created_at) AS earliest
                FROM calls
                WHERE status = 'done'
                GROUP BY workspace_id
            ) sub
            WHERE sub.workspace_id = w.id
            """
        )
    )


def downgrade() -> None:
    op.drop_column("workspaces", "paywall_unlocked_at")
    op.drop_column("workspaces", "plan")
    WORKSPACE_PLAN_ENUM.drop(op.get_bind(), checkfirst=True)
