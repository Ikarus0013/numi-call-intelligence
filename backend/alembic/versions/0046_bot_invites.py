"""bot_invites (NUM-1121, invite-Numi UX + live join-status)

Additive only: a new ``bot_invites`` table that ties a workspace's "invite Numi"
action to a NUM-1119 orchestrator session, caching the last honest join-status so
the (meet) shell can render joining/in_lobby/admitted/capturing/processing/
done/failed and never a silent drop. The orchestrator's session store is global
and in-memory; this row is the workspace-scoping + durable status cache in front
of it.

Revision ID: 0046
Revises: 0045
Create Date: 2026-07-11
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bot_invites",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_by_user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("session_id", sa.VARCHAR(), nullable=False),
        sa.Column("meeting_url", sa.VARCHAR(), nullable=False),
        sa.Column("platform", sa.VARCHAR(), nullable=False, server_default="teams"),
        sa.Column("title", sa.VARCHAR(), nullable=True),
        sa.Column("last_state", sa.VARCHAR(), nullable=False, server_default="joining"),
        sa.Column("last_raw_status", sa.VARCHAR(), nullable=True),
        sa.Column("error_reason", sa.VARCHAR(), nullable=True),
        sa.Column(
            "announce_posted",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("announce_method", sa.VARCHAR(), nullable=True),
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
    )
    op.create_index(
        "ix_bot_invites_workspace_id", "bot_invites", ["workspace_id"]
    )
    op.create_index("ix_bot_invites_session_id", "bot_invites", ["session_id"])


def downgrade() -> None:
    op.drop_index("ix_bot_invites_session_id", table_name="bot_invites")
    op.drop_index("ix_bot_invites_workspace_id", table_name="bot_invites")
    op.drop_table("bot_invites")
