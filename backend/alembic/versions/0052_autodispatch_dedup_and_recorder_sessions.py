"""auto-dispatch dedup key + local-recorder session registry (NUM-1251)

Two additive changes the auto-dispatch poller (NUM-1251, parent NUM-1245) needs
on top of the sync (0050) + rules (0051) foundation:

1. ``bot_invites`` gains ``google_event_id`` (nullable). This is the dedup key:
   the dispatcher writes it on every auto-dispatched invite so a second poll,
   seeing an invite already exists for that event, never double-dispatches. It
   is nullable because a human "invite Numi" paste (NUM-1121) has no calendar
   event behind it — only auto-dispatched rows carry it. A partial index (WHERE
   google_event_id IS NOT NULL) keeps the dedup lookup cheap without touching
   the paste-invite rows.

2. A new ``local_recorder_sessions`` table. NUM-1104's browser tab-recorder had
   no server-side "recording in progress" signal (a recording only became a
   ``meetings`` row on upload, i.e. after it finished). The dispatcher must back
   off when a human is already recording locally (local recorder wins), so the
   recorder now heartbeats a session row while it records; the dispatcher treats
   a workspace with a live (non-ended, recently-heartbeated) session as covered
   and does not auto-join. Workspace-scoped for the NUM-457 guard.

Revision ID: 0052
Revises: 0051
Create Date: 2026-07-28
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "bot_invites",
        sa.Column("google_event_id", sa.VARCHAR(), nullable=True),
    )
    # Partial index: only auto-dispatched invites carry a google_event_id, so the
    # dedup lookup (workspace_id, google_event_id) never scans the paste-invite
    # rows. Not UNIQUE — a genuinely failed auto-join may be re-attempted later,
    # and the dispatcher's own "already an invite for this event" check is what
    # enforces one-bot-per-event on the happy path.
    op.create_index(
        "ix_bot_invites_workspace_google_event",
        "bot_invites",
        ["workspace_id", "google_event_id"],
        postgresql_where=sa.text("google_event_id IS NOT NULL"),
    )

    op.create_table(
        "local_recorder_sessions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # SET NULL, not CASCADE: the session is an ephemeral "someone is recording
        # now" signal, not a personal credential — it can outlive the user row.
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        # The browser-minted id the recorder sends on every heartbeat so the
        # endpoint upserts one row per recording instead of appending.
        sa.Column("client_session_id", sa.VARCHAR(), nullable=False),
        sa.Column(
            "started_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        # Advanced on every heartbeat; a session whose heartbeat is stale is
        # treated as dead (the tab closed without a clean "end").
        sa.Column(
            "heartbeat_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        # Set when the recorder stops/cancels cleanly. NULL == still recording.
        sa.Column("ended_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "client_session_id",
            name="uq_local_recorder_session_workspace_client",
        ),
    )
    # The dispatcher's back-off probe filters (workspace_id, ended_at IS NULL,
    # heartbeat_at >= threshold); index the live-session lookup.
    op.create_index(
        "ix_local_recorder_sessions_workspace_active",
        "local_recorder_sessions",
        ["workspace_id", "heartbeat_at"],
        postgresql_where=sa.text("ended_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_local_recorder_sessions_workspace_active",
        table_name="local_recorder_sessions",
    )
    op.drop_table("local_recorder_sessions")
    op.drop_index(
        "ix_bot_invites_workspace_google_event",
        table_name="bot_invites",
    )
    op.drop_column("bot_invites", "google_event_id")
