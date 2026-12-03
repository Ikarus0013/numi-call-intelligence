"""create audit_events + audit_retention_log (NUM-404)

Append-only, workspace-scoped security audit trail backing GDPR Art. 30 /
SOC2 CC7 (plan NUM-403). Each row is chained per workspace with a SHA-256
hash (prev_hash -> row_hash) computed in the app.

Tamper resistance (plan §"Tamper resistance"):
  - per-workspace hash chain (app-computed),
  - this migration adds a BEFORE UPDATE OR DELETE trigger that raises, so
    even a connection that somehow holds UPDATE/DELETE grants cannot mutate
    history,
  - (ops, not in this migration) the application DB role should hold only
    INSERT, SELECT on audit_events; schema/admin work uses a separate role.

audit_retention_log records purge operations and is never purged.

Revision ID: 0016
Revises: 0015
Create Date: 2026-05-26
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "audit_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_type", sa.Text(), nullable=False),
        sa.Column("action_type", sa.Text(), nullable=False),
        sa.Column("target_type", sa.Text(), nullable=False),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("ip", postgresql.INET(), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("request_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "metadata",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("prev_hash", sa.LargeBinary(), nullable=True),
        sa.Column("row_hash", sa.LargeBinary(), nullable=False),
        sa.Column("redacted_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"]),
    )

    op.create_index(
        "ix_audit_workspace_created",
        "audit_events",
        ["workspace_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_audit_workspace_actor",
        "audit_events",
        ["workspace_id", "actor_user_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_audit_workspace_target",
        "audit_events",
        ["workspace_id", "target_type", "target_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_audit_workspace_action",
        "audit_events",
        ["workspace_id", "action_type", sa.text("created_at DESC")],
    )

    # Append-only guard. Casual app-tier UPDATE/DELETE is rejected. Two
    # controlled exceptions, each gated by a per-transaction session GUC so the
    # ordinary application role cannot trip them by accident:
    #   * UPDATE — only for GDPR PII redaction: requires
    #     `audit.allow_redaction = on`, must leave prev_hash/row_hash/created_at
    #     untouched (chain linkage stays valid; verifier skips redacted bodies).
    #   * DELETE — only for the retention purge job / workspace teardown:
    #     requires `audit.allow_purge = on`.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION audit_events_append_only()
        RETURNS TRIGGER AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF current_setting('audit.allow_purge', true) IS DISTINCT FROM 'on' THEN
                    RAISE EXCEPTION 'audit_events is append-only: DELETE is not permitted'
                        USING ERRCODE = 'restrict_violation';
                END IF;
                RETURN OLD;
            END IF;

            -- UPDATE path
            IF current_setting('audit.allow_redaction', true) IS DISTINCT FROM 'on' THEN
                RAISE EXCEPTION 'audit_events is append-only: UPDATE is not permitted'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF NEW.row_hash IS DISTINCT FROM OLD.row_hash
               OR NEW.prev_hash IS DISTINCT FROM OLD.prev_hash
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'audit_events redaction must not alter hashes or created_at'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_events_append_only
        BEFORE UPDATE OR DELETE ON audit_events
        FOR EACH ROW EXECUTE FUNCTION audit_events_append_only();
        """
    )

    op.create_table(
        "audit_retention_log",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("operation", sa.Text(), nullable=False),
        sa.Column(
            "rows_affected", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "detail",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], ondelete="CASCADE"
        ),
    )
    op.create_index(
        "ix_audit_retention_workspace_created",
        "audit_retention_log",
        ["workspace_id", sa.text("created_at DESC")],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_audit_retention_workspace_created", table_name="audit_retention_log"
    )
    op.drop_table("audit_retention_log")

    op.execute("DROP TRIGGER IF EXISTS trg_audit_events_append_only ON audit_events")
    op.execute("DROP FUNCTION IF EXISTS audit_events_append_only()")

    op.drop_index("ix_audit_workspace_action", table_name="audit_events")
    op.drop_index("ix_audit_workspace_target", table_name="audit_events")
    op.drop_index("ix_audit_workspace_actor", table_name="audit_events")
    op.drop_index("ix_audit_workspace_created", table_name="audit_events")
    op.drop_table("audit_events")
