"""bot_invites.capture_nonce (NUM-1335, bind captures to a secret, not the meeting code)

The NUM-1176 binding maps a bot capture back to the inviting workspace by the
platform-native meeting id (0048). That id is NOT a secret: a Google Meet
``native_meeting_id`` is just the ``xxx-yyyy-zzz`` room code, known to every
participant. So any workspace that knows a victim's code can mint a BotInvite
row for it and — because the resolver was newest-invite-wins — steal the
victim's capture into its own workspace (cross-tenant transcript leak).

This adds a per-invite SECRET the capture binding can key on instead. It is
minted at invite time, carried through the orchestrator + bot to the pull
adapter, and echoed back on ``/meetings/upload`` / ``/meetings/capture-failed``.
The resolver keys the workspace off this nonce, not the meeting code, and still
REFUSES (never guesses) on no-match.

Nullable + UNIQUE: invites created before this migration have no nonce and
their in-flight captures fail CLOSED (refused) rather than falling back to the
guessable code path — a handful of dropped legacy captures is acceptable;
keeping the guessable binding alive through the rollout is not (CEO call
2026-07-31). The unique index makes the nonce a real single-row key.

Revision ID: 0057
Revises: 0055
Create Date: 2026-07-31
"""

import sqlalchemy as sa
from alembic import op

revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "bot_invites",
        sa.Column("capture_nonce", sa.VARCHAR(), nullable=True),
    )
    # UNIQUE so a nonce resolves to exactly one invite row. Partial (NULL-free)
    # so the many pre-nonce/in-flight rows that share NULL do not collide.
    op.create_index(
        "uq_bot_invites_capture_nonce",
        "bot_invites",
        ["capture_nonce"],
        unique=True,
        postgresql_where=sa.text("capture_nonce IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_bot_invites_capture_nonce", table_name="bot_invites")
    op.drop_column("bot_invites", "capture_nonce")
