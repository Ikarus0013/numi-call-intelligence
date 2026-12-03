"""bot_invites.native_meeting_id (NUM-1176, bind captures to the inviter)

Additive only: store the platform-native meeting id the orchestrator resolved
when the bot was spawned (Teams: the full join URL; Meet: the meeting code).
The Vexa capture stack keys the meeting by this id, so the pull adapter can
echo it back on `/meetings/upload` and the backend can land the capture in the
INVITING workspace instead of wherever the static upload token pointed.

Nullable: invites created before this migration (or whose orchestrator
response lacked the field) simply cannot be bound — new invites always can.

Revision ID: 0048
Revises: 0047
Create Date: 2026-07-22
"""

import sqlalchemy as sa
from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "bot_invites",
        sa.Column("native_meeting_id", sa.VARCHAR(), nullable=True),
    )
    op.create_index(
        "ix_bot_invites_native_meeting_id", "bot_invites", ["native_meeting_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_bot_invites_native_meeting_id", table_name="bot_invites")
    op.drop_column("bot_invites", "native_meeting_id")
