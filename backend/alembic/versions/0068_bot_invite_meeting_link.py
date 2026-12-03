"""bot_invites.meeting_id + processing_at (NUM-1601, let an invite reach a terminal state)

`processing` was a dead end. The orchestrator's session state machine had no
path out of it (NUM-1601 probe: live session 785822bf sat in `processing` while
its `updated_at` kept ticking, 26 minutes after the meeting ended), and nothing
on our side mapped the finished Meeting row back onto the invite. So the card on
/meetings rendered "Meeting ended - processing the transcript" forever, with a
mid-way stepper, even though the transcript had already been produced.

Two columns close that:

``meeting_id`` — the meeting row this invite's capture actually landed in. The
upload path already resolves the exact invite from the per-invite
``capture_nonce`` secret (NUM-1335), so this is an exact link, not a heuristic
match on workspace + timestamp. It is what lets the invite reach `done` when the
transcript is really there, and what the card links to.

``processing_at`` — when the invite first entered `processing`, so the handoff
window is bounded and the card can never spin indefinitely. ``updated_at``
cannot serve: the 4s status poll rewrites it every tick, so a stalled invite
looks perpetually fresh.

Both nullable and backfill-free. Invites already stuck in `processing` have no
``processing_at``; the reconciler falls back to ``updated_at`` for them, so they
resolve on the next poll instead of needing a data migration.

Revision ID: 0068
Revises: 0067
Create Date: 2026-09-07
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0068"
down_revision = "0067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "bot_invites",
        sa.Column("meeting_id", UUID(as_uuid=True), nullable=True),
    )
    # SET NULL, not CASCADE: deleting a meeting (NUM-1160) must not delete the
    # invite audit row that recorded the bot being sent to that meeting.
    op.create_foreign_key(
        "fk_bot_invites_meeting_id",
        "bot_invites",
        "meetings",
        ["meeting_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_bot_invites_meeting_id", "bot_invites", ["meeting_id"])
    op.add_column(
        "bot_invites",
        sa.Column("processing_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("bot_invites", "processing_at")
    op.drop_index("ix_bot_invites_meeting_id", table_name="bot_invites")
    op.drop_constraint("fk_bot_invites_meeting_id", "bot_invites", type_="foreignkey")
    op.drop_column("bot_invites", "meeting_id")
