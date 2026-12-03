"""meeting ACL: visibility + groups + shares (NUM-1359, NUM-1290 C1)

Foundation for per-recording access control (Ruben's confidentiality ask).
Additive + a non-destructive backfill:

  * `meetings.visibility` enum ('private' | 'workspace'). Column is added with
    server_default 'private' so NEW rows are owner-only by default, then every
    PRE-EXISTING row is backfilled to 'workspace' so nobody loses access to a
    meeting they can currently see (the sample meeting and null-owner rows
    included — the blanket UPDATE covers all three backfill cases).
  * `meeting_groups`        — named user set per workspace.
  * `meeting_group_members` — group membership, unique(group_id, user_id).
  * `meeting_shares`        — meeting granted to a group, unique(meeting_id, group_id).

All three tables are workspace-scoped (own `workspace_id` + index) so the
scope guard applies; the ACL is an AND-predicate on top of the mandatory
workspace filter, never a replacement (enforcement lands in NUM-1290 C2).

Revision ID: 0057
Revises: 0056
Create Date: 2026-08-05

Note on numbering: this was originally drafted as `0057` off head `0056`, but
sibling branches (capture-nonce, integration-requests, chat-conversations) landed
`0057`/`0058`/`0059` on main first — the alembic cross-branch collision the ticket
flagged. Rebased onto the current head `0062` (meeting_chunks -> failure-backoff) and renumbered to `0063`. The up/down
here are self-contained.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # --- meetings.visibility -------------------------------------------------
    # PostgreSQL has no CREATE TYPE IF NOT EXISTS; guard idempotently (matches
    # the meetingstatus pattern in 0041).
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE meetingvisibility AS ENUM ('private', 'workspace');
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
    """)
    # Add NOT NULL with server_default 'private' — existing rows momentarily get
    # 'private' from the default, then the backfill below flips every pre-existing
    # row to 'workspace'. The server_default stays 'private', so rows inserted
    # AFTER this migration are owner-only by default.
    op.add_column(
        "meetings",
        sa.Column(
            "visibility",
            postgresql.ENUM(name="meetingvisibility", create_type=False),
            nullable=False,
            server_default="private",
        ),
    )
    # Non-destructive backfill: everything that exists at migration time stays
    # workspace-visible (covers existing meetings, the seeded sample, and
    # null-owner rows in one statement).
    op.execute("UPDATE meetings SET visibility = 'workspace'")

    # --- meeting_groups ------------------------------------------------------
    op.create_table(
        "meeting_groups",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.VARCHAR(), nullable=False),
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
    )
    op.create_index(
        "ix_meeting_groups_workspace_id", "meeting_groups", ["workspace_id"]
    )

    # --- meeting_group_members ----------------------------------------------
    op.create_table(
        "meeting_group_members",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "group_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("meeting_groups.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "group_id", "user_id", name="uq_meeting_group_members_group_user"
        ),
    )
    op.create_index(
        "ix_meeting_group_members_workspace_id",
        "meeting_group_members",
        ["workspace_id"],
    )
    op.create_index(
        "ix_meeting_group_members_group_id", "meeting_group_members", ["group_id"]
    )
    op.create_index(
        "ix_meeting_group_members_user_id", "meeting_group_members", ["user_id"]
    )

    # --- meeting_shares ------------------------------------------------------
    op.create_table(
        "meeting_shares",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "meeting_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("meetings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "group_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("meeting_groups.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "meeting_id", "group_id", name="uq_meeting_shares_meeting_group"
        ),
    )
    op.create_index(
        "ix_meeting_shares_workspace_id", "meeting_shares", ["workspace_id"]
    )
    op.create_index(
        "ix_meeting_shares_meeting_id", "meeting_shares", ["meeting_id"]
    )
    op.create_index(
        "ix_meeting_shares_group_id", "meeting_shares", ["group_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_meeting_shares_group_id", table_name="meeting_shares")
    op.drop_index("ix_meeting_shares_meeting_id", table_name="meeting_shares")
    op.drop_index("ix_meeting_shares_workspace_id", table_name="meeting_shares")
    op.drop_table("meeting_shares")

    op.drop_index(
        "ix_meeting_group_members_user_id", table_name="meeting_group_members"
    )
    op.drop_index(
        "ix_meeting_group_members_group_id", table_name="meeting_group_members"
    )
    op.drop_index(
        "ix_meeting_group_members_workspace_id", table_name="meeting_group_members"
    )
    op.drop_table("meeting_group_members")

    op.drop_index("ix_meeting_groups_workspace_id", table_name="meeting_groups")
    op.drop_table("meeting_groups")

    op.drop_column("meetings", "visibility")
    op.execute("DROP TYPE IF EXISTS meetingvisibility")
