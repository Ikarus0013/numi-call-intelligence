"""first-class Doer objects: action items + decisions (NUM-1443, NUM-1398 Phase 3)

Additive-only. Promotes the action items / decisions that ``summarize_meeting``
already extracts into the ``meetings.summary`` blob to first-class,
workspace-scoped, ACL-inherited rows the Doer roadmap can act on (status,
delivery, cross-meeting queries).

  * ``meeting_action_items`` — task + best-effort owner + optional due-date +
    grounding quote/timestamp + open/done status.
  * ``meeting_decisions``    — decision + grounding quote/timestamp.

Both CASCADE off ``meetings`` (deleting a meeting purges its Doer objects) and
off ``workspaces``. No backfill: existing meetings gain objects on their next
re-run once ``DOER_EXTRACTION_ENABLED`` is on. Nothing on the ``meetings`` row
changes, so downgrade is a clean pair of DROP TABLEs.

Revision ID: 0066
Revises: 0065
Create Date: 2026-08-11
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0066"
down_revision = "0065"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # PostgreSQL has no CREATE TYPE IF NOT EXISTS; guard idempotently (matches
    # the meetingstatus/meetingvisibility pattern in 0041/0063).
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE meetingactionitemstatus AS ENUM ('open', 'done');
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
    """)

    # --- meeting_action_items -----------------------------------------------
    op.create_table(
        "meeting_action_items",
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
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("owner_speaker", sa.VARCHAR(), nullable=True),
        sa.Column("due_date", sa.VARCHAR(), nullable=True),
        sa.Column("source_quote", sa.Text(), nullable=False),
        sa.Column("source_timestamp", sa.Float(), nullable=True),
        sa.Column(
            "status",
            postgresql.ENUM(name="meetingactionitemstatus", create_type=False),
            nullable=False,
            server_default="open",
        ),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_meeting_action_items_workspace_id",
        "meeting_action_items",
        ["workspace_id"],
    )
    op.create_index(
        "ix_meeting_action_items_meeting_id",
        "meeting_action_items",
        ["meeting_id"],
    )

    # --- meeting_decisions ---------------------------------------------------
    op.create_table(
        "meeting_decisions",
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
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("source_quote", sa.Text(), nullable=False),
        sa.Column("source_timestamp", sa.Float(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_meeting_decisions_workspace_id",
        "meeting_decisions",
        ["workspace_id"],
    )
    op.create_index(
        "ix_meeting_decisions_meeting_id",
        "meeting_decisions",
        ["meeting_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_meeting_decisions_meeting_id", table_name="meeting_decisions")
    op.drop_index(
        "ix_meeting_decisions_workspace_id", table_name="meeting_decisions"
    )
    op.drop_table("meeting_decisions")
    op.drop_index(
        "ix_meeting_action_items_meeting_id", table_name="meeting_action_items"
    )
    op.drop_index(
        "ix_meeting_action_items_workspace_id", table_name="meeting_action_items"
    )
    op.drop_table("meeting_action_items")
    op.execute("DROP TYPE IF EXISTS meetingactionitemstatus")
