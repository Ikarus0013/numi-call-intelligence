"""desktop_auth_codes table (NUM-1466, desktop OAuth via system browser)

Additive only: a new `desktop_auth_codes` table holding single-use, short-TTL
(<=60s) one-time codes for the return leg of the desktop Google-OAuth flow
(RFC 8252, Authorization Code + PKCE for native apps). Only the SHA-256 hash of
each code is stored; the plaintext lives only on the numi://auth/callback
deep-link for the seconds until it is exchanged. The code is bound to the
desktop's PKCE `code_challenge` and consumed under a row lock (`used_at`). See
app/models/desktop_auth_code.py and app/api/auth_desktop.py.

Revision ID: 0064
Revises: 0063
Create Date: 2026-08-12
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0064"
down_revision = "0063"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "desktop_auth_codes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("code_hash", sa.VARCHAR(), nullable=False),
        sa.Column("code_challenge", sa.VARCHAR(), nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("result_kind", sa.VARCHAR(), nullable=False),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("expires_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("used_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )
    # Unique: a hash maps to exactly one code row; the exchange looks up by
    # this column, so the equality is the constant-time comparator.
    op.create_index(
        "ix_desktop_auth_codes_code_hash",
        "desktop_auth_codes",
        ["code_hash"],
        unique=True,
    )
    op.create_index(
        "ix_desktop_auth_codes_user_id",
        "desktop_auth_codes",
        ["user_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_desktop_auth_codes_user_id", table_name="desktop_auth_codes"
    )
    op.drop_index(
        "ix_desktop_auth_codes_code_hash", table_name="desktop_auth_codes"
    )
    op.drop_table("desktop_auth_codes")
