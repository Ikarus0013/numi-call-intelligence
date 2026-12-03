"""calendar event attendee candidate-name pool (NUM-1276)

Additive only. A new ``calendar_event_attendees`` table: the per-event snapshot
of who was invited, keyed ``(connection_id, google_event_id, email)`` and
carrying the Google ``displayName`` the sync otherwise drops. The auto-dispatch
poller (NUM-1251) writes it when it spawns a bot; the manual naming UI
(NUM-1275) reads it via ``BotInvite.google_event_id`` to offer real names for a
landed recording. CASCADE-deleted with its connection, workspace-scoped for the
NUM-457 guard.

Revision ID: 0054
Revises: 0053
Create Date: 2026-07-30
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "calendar_event_attendees",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "connection_id",
            UUID(as_uuid=True),
            sa.ForeignKey("google_calendar_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("google_event_id", sa.VARCHAR(), nullable=False),
        sa.Column("email", sa.VARCHAR(), nullable=False),
        sa.Column("display_name", sa.VARCHAR(), nullable=True),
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
            "connection_id",
            "google_event_id",
            "email",
            name="uq_calendar_event_attendee_connection_event_email",
        ),
    )
    op.create_index(
        "ix_calendar_event_attendees_workspace_id",
        "calendar_event_attendees",
        ["workspace_id"],
    )
    op.create_index(
        "ix_calendar_event_attendees_connection_id",
        "calendar_event_attendees",
        ["connection_id"],
    )
    op.create_index(
        "ix_calendar_event_attendees_workspace_event",
        "calendar_event_attendees",
        ["workspace_id", "google_event_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_calendar_event_attendees_workspace_event",
        table_name="calendar_event_attendees",
    )
    op.drop_index(
        "ix_calendar_event_attendees_connection_id",
        table_name="calendar_event_attendees",
    )
    op.drop_index(
        "ix_calendar_event_attendees_workspace_id",
        table_name="calendar_event_attendees",
    )
    op.drop_table("calendar_event_attendees")
