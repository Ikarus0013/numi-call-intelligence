"""rep_invites table (NUM-560 / NUM-401 / NUM-620)

Creates `rep_invites` for the rep invitation flow:
- workspace_id stores the target workspace at invite-creation time so the
  accept flow never needs to re-resolve it from the inviter's membership
- partial unique index on lower(email) where invite is still live
  (not accepted and not revoked) so a given email can only have one
  outstanding invite at a time, but historical rows remain
- token_hash indexed for lookup on accept
- role defaults to 'rep' using the existing `reprole` enum
- invited_by_rep_id FKs `users.id` (reps was renamed to users in 0014)

Revision ID: 0017
Revises: 0016
Create Date: 2026-05-29
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rep_invites",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("email", sa.VARCHAR(), nullable=False),
        sa.Column(
            "role",
            postgresql.ENUM("manager", "rep", name="reprole", create_type=False),
            nullable=False,
            server_default="rep",
        ),
        sa.Column(
            "invited_by_rep_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.VARCHAR(), nullable=False),
        sa.Column("expires_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_rep_invites_workspace_id", "rep_invites", ["workspace_id"]
    )
    op.create_index(
        "ix_rep_invites_token_hash", "rep_invites", ["token_hash"]
    )
    op.create_index(
        "ix_rep_invites_email_live",
        "rep_invites",
        [sa.text("lower(email)")],
        unique=True,
        postgresql_where=sa.text(
            "accepted_at IS NULL AND revoked_at IS NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index("ix_rep_invites_email_live", table_name="rep_invites")
    op.drop_index("ix_rep_invites_token_hash", table_name="rep_invites")
    op.drop_index("ix_rep_invites_workspace_id", table_name="rep_invites")
    op.drop_table("rep_invites")
