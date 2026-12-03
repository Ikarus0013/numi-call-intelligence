"""auth schema: workspaces, users, sessions, tokens (NUM-454)

Lands the multi-tenant auth foundation:
- creates `workspaces`, `workspace_members`, `auth_sessions`,
  `email_verification_tokens`, `password_reset_tokens`
- renames `reps` -> `users`; renames `hashed_password` -> `password_hash`
  (nullable) and adds `token_version`, `email_verified_at`
- adds `workspace_id` to workspace-owned tables (`calls`,
  `coaching_results`, `practice_sessions`) and backfills one default
  'personal' workspace per existing user

Note: `webhook_events` is listed in the spec but does not exist in the
current schema, so nothing to add there.

Revision ID: 0014
Revises: 0013
Create Date: 2026-05-26
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # --- workspaces ------------------------------------------------------
    op.create_table(
        "workspaces",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("name", sa.VARCHAR(), nullable=False),
        sa.Column("slug", sa.VARCHAR(), nullable=True, unique=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )

    # --- users (rename reps -> users) -----------------------------------
    op.rename_table("reps", "users")
    op.alter_column("users", "hashed_password", new_column_name="password_hash")
    op.alter_column("users", "password_hash", nullable=True)
    op.add_column(
        "users",
        sa.Column(
            "token_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "email_verified_at",
            sa.TIMESTAMP(timezone=True),
            nullable=True,
        ),
    )

    # --- workspace_members ----------------------------------------------
    op.create_table(
        "workspace_members",
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.VARCHAR(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("workspace_id", "user_id"),
    )
    op.create_index(
        "ix_workspace_members_user_id", "workspace_members", ["user_id"]
    )

    # --- auth_sessions ---------------------------------------------------
    op.create_table(
        "auth_sessions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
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
        sa.Column("refresh_token_hash", sa.VARCHAR(), nullable=False),
        sa.Column("ua", sa.Text(), nullable=True),
        sa.Column("ip", sa.VARCHAR(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "last_used_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("expires_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])
    op.create_index(
        "ix_auth_sessions_refresh_token_hash",
        "auth_sessions",
        ["refresh_token_hash"],
        unique=True,
    )

    # --- email_verification_tokens --------------------------------------
    op.create_table(
        "email_verification_tokens",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.VARCHAR(), nullable=False),
        sa.Column("expires_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("used_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("user_id", "token_hash"),
    )

    # --- password_reset_tokens ------------------------------------------
    op.create_table(
        "password_reset_tokens",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.VARCHAR(), nullable=False),
        sa.Column("expires_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("used_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("requested_ip", sa.VARCHAR(), nullable=True),
        sa.Column("requested_ua", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("user_id", "token_hash"),
    )

    # --- workspace_id on owned tables (nullable, backfill, then NOT NULL)
    for table in ("calls", "coaching_results", "practice_sessions"):
        op.add_column(
            table,
            sa.Column(
                "workspace_id", postgresql.UUID(as_uuid=True), nullable=True
            ),
        )

    # Backfill: one personal workspace per existing user, membership as
    # owner, and stamp workspace_id on each owned row via user FK.
    op.execute(
        """
        INSERT INTO workspaces (id, name, slug, created_at)
        SELECT gen_random_uuid(), u.name || '''s Workspace',
               'personal-' || u.id::text, now()
        FROM users u
        """
    )
    op.execute(
        """
        INSERT INTO workspace_members (workspace_id, user_id, role, created_at)
        SELECT w.id, u.id, 'owner', now()
        FROM users u
        JOIN workspaces w ON w.slug = 'personal-' || u.id::text
        """
    )

    # calls: stamp via rep_id (uploaded_by_rep_id as fallback)
    op.execute(
        """
        UPDATE calls c SET workspace_id = wm.workspace_id
        FROM workspace_members wm
        WHERE wm.user_id = COALESCE(c.rep_id, c.uploaded_by_rep_id)
        """
    )
    # any calls without a rep get assigned to the first workspace (rare /
    # legacy rows); leave NULL if no users exist (fresh DB)
    op.execute(
        """
        UPDATE calls SET workspace_id = (
            SELECT id FROM workspaces ORDER BY created_at LIMIT 1
        )
        WHERE workspace_id IS NULL
          AND EXISTS (SELECT 1 FROM workspaces)
        """
    )

    # coaching_results: stamp via the parent call
    op.execute(
        """
        UPDATE coaching_results cr SET workspace_id = c.workspace_id
        FROM calls c
        WHERE c.id = cr.call_id
        """
    )

    # practice_sessions: stamp via rep_id
    op.execute(
        """
        UPDATE practice_sessions ps SET workspace_id = wm.workspace_id
        FROM workspace_members wm
        WHERE wm.user_id = ps.rep_id
        """
    )

    # Now enforce NOT NULL + FK + index. If table is empty NOT NULL is
    # trivially satisfied; if non-empty rows lacked a backfill source they
    # got the first workspace above.
    for table in ("calls", "coaching_results", "practice_sessions"):
        op.alter_column(table, "workspace_id", nullable=False)
        op.create_foreign_key(
            f"fk_{table}_workspace_id",
            table,
            "workspaces",
            ["workspace_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.create_index(
            f"ix_{table}_workspace_id", table, ["workspace_id"]
        )


def downgrade() -> None:
    for table in ("calls", "coaching_results", "practice_sessions"):
        op.drop_index(f"ix_{table}_workspace_id", table_name=table)
        op.drop_constraint(f"fk_{table}_workspace_id", table, type_="foreignkey")
        op.drop_column(table, "workspace_id")

    op.drop_table("password_reset_tokens")
    op.drop_table("email_verification_tokens")
    op.drop_index("ix_auth_sessions_refresh_token_hash", table_name="auth_sessions")
    op.drop_index("ix_auth_sessions_user_id", table_name="auth_sessions")
    op.drop_table("auth_sessions")
    op.drop_index("ix_workspace_members_user_id", table_name="workspace_members")
    op.drop_table("workspace_members")

    op.drop_column("users", "email_verified_at")
    op.drop_column("users", "token_version")
    op.alter_column("users", "password_hash", nullable=False)
    op.alter_column("users", "password_hash", new_column_name="hashed_password")
    op.rename_table("users", "reps")

    op.drop_table("workspaces")
