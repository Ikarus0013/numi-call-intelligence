"""lifecycle first-meeting idempotency stamps (NUM-1740)

Additive-only. Two activation-funnel timestamps for the PLG lifecycle loop:

  * ``workspaces.first_meeting_recorded_at`` — set when the workspace's
    FIRST recording lands in the processing pipeline; gates the
    ``first_meeting_recorded`` PostHog event.
  * ``workspaces.first_meeting_summarized_at`` — set when the workspace's
    FIRST meeting reaches ``done`` with a summary; gates the
    ``first_meeting_summarized`` event and the "book 15 min with Ron"
    lifecycle trigger.

No backfill: existing workspaces fill organically on their next meeting
(the lifecycle loop only targets new signups). Downgrade is a clean pair
of DROP COLUMNs.

Revision ID: 0070
Revises: 0069
Create Date: 2026-11-05
"""

import sqlalchemy as sa
from alembic import op

revision = "0070"
down_revision = "0069"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column(
            "first_meeting_recorded_at", sa.TIMESTAMP(timezone=True), nullable=True
        ),
    )
    op.add_column(
        "workspaces",
        sa.Column(
            "first_meeting_summarized_at", sa.TIMESTAMP(timezone=True), nullable=True
        ),
    )


def downgrade() -> None:
    op.drop_column("workspaces", "first_meeting_summarized_at")
    op.drop_column("workspaces", "first_meeting_recorded_at")
