"""calendar auto-join rules + per-event overrides (NUM-1250)

Additive only. Two changes on top of the NUM-1248 foundation (0050):

1. ``google_calendar_connections`` gains the per-connection rule config:
   * ``auto_join_enabled`` — master toggle, server default FALSE so connecting a
     calendar never silently arms auto-join.
   * ``auto_join_scope`` — VARCHAR, server default ``only_owned``. Deliberately
     NOT ``all``: the "never silent all" requirement of NUM-1250.

2. A new ``calendar_event_decisions`` table: explicit per-event join/skip
   overrides keyed ``(connection_id, google_event_id)``, CASCADE-deleted with the
   connection, workspace-scoped for the NUM-457 guard.

Revision ID: 0051
Revises: 0050
Create Date: 2026-07-28
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "google_calendar_connections",
        sa.Column(
            "auto_join_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "google_calendar_connections",
        sa.Column(
            "auto_join_scope",
            sa.VARCHAR(),
            nullable=False,
            server_default="only_owned",
        ),
    )

    op.create_table(
        "calendar_event_decisions",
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
            sa.ForeignKey(
                "google_calendar_connections.id", ondelete="CASCADE"
            ),
            nullable=False,
        ),
        sa.Column("google_event_id", sa.VARCHAR(), nullable=False),
        sa.Column("decision", sa.VARCHAR(), nullable=False),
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
            name="uq_calendar_event_decision_connection_event",
        ),
    )
    op.create_index(
        "ix_calendar_event_decisions_workspace_id",
        "calendar_event_decisions",
        ["workspace_id"],
    )
    op.create_index(
        "ix_calendar_event_decisions_connection_id",
        "calendar_event_decisions",
        ["connection_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_calendar_event_decisions_connection_id",
        table_name="calendar_event_decisions",
    )
    op.drop_index(
        "ix_calendar_event_decisions_workspace_id",
        table_name="calendar_event_decisions",
    )
    op.drop_table("calendar_event_decisions")
    op.drop_column("google_calendar_connections", "auto_join_scope")
    op.drop_column("google_calendar_connections", "auto_join_enabled")
