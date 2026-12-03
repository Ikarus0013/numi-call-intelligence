"""meeting_api_tokens table (NUM-1066, read-only MCP + API)

Additive only: a new `meeting_api_tokens` table holding long-lived,
workspace-scoped, read-only bearer credentials for the sovereign meeting read
surface (`/mcp/v1/...` + MCP server). Only the SHA-256 hash of each token is
stored; the plaintext is shown once at mint time. See
app/core/api_token.py and app/models/meeting_api_token.py.

Revision ID: 0042
Revises: 0041
Create Date: 2026-07-08
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "meeting_api_tokens",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.VARCHAR(), nullable=True),
        sa.Column("token_prefix", sa.VARCHAR(), nullable=False),
        sa.Column("token_hash", sa.VARCHAR(), nullable=False),
        sa.Column(
            "created_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("last_used_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_meeting_api_tokens_workspace_id",
        "meeting_api_tokens",
        ["workspace_id"],
    )
    # Unique: a hash maps to exactly one token row; the auth verifier looks up
    # by this column, so the equality is the constant-time comparator.
    op.create_index(
        "ix_meeting_api_tokens_token_hash",
        "meeting_api_tokens",
        ["token_hash"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_meeting_api_tokens_token_hash", table_name="meeting_api_tokens"
    )
    op.drop_index(
        "ix_meeting_api_tokens_workspace_id", table_name="meeting_api_tokens"
    )
    op.drop_table("meeting_api_tokens")
