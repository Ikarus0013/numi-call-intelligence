"""google_calendar_connections (NUM-1248, calendar auto-join foundation)

Additive only: a new ``google_calendar_connections`` table storing a per-user
Google Calendar OAuth **refresh token** — reversibly encrypted
(``refresh_token_ciphertext``, app/core/crypto.py), NOT the hash-only pattern of
``meeting_api_tokens`` — so the NUM-1251 dispatcher can read *when* to auto-join a
meeting. Workspace-scoped like ``bot_invites``. ``provider`` (default "google")
keeps a later Outlook adapter a new row value, not a schema change. One live
connection per (workspace, user, provider) via a unique constraint (reconnect
updates in place).

Revision ID: 0050
Revises: 0049
Create Date: 2026-07-28
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0050"
down_revision = "0049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "google_calendar_connections",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "provider", sa.VARCHAR(), nullable=False, server_default="google"
        ),
        sa.Column("refresh_token_ciphertext", sa.VARCHAR(), nullable=False),
        sa.Column("scopes", sa.VARCHAR(), nullable=False, server_default=""),
        sa.Column("sync_token", sa.VARCHAR(), nullable=True),
        sa.Column("last_synced_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "status", sa.VARCHAR(), nullable=False, server_default="connected"
        ),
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
            "user_id",
            "provider",
            name="uq_gcal_connection_workspace_user_provider",
        ),
    )
    op.create_index(
        "ix_google_calendar_connections_workspace_id",
        "google_calendar_connections",
        ["workspace_id"],
    )
    op.create_index(
        "ix_google_calendar_connections_user_id",
        "google_calendar_connections",
        ["user_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_google_calendar_connections_user_id",
        table_name="google_calendar_connections",
    )
    op.drop_index(
        "ix_google_calendar_connections_workspace_id",
        table_name="google_calendar_connections",
    )
    op.drop_table("google_calendar_connections")
