"""meetings table (NUM-1064, sovereign meeting assistant MVP)

Additive only: a new `meetings` table for the upload -> transcript ->
neutral speakers -> summary path (NUM-1057 P1). Kept separate from `calls`
on purpose — a meeting has no rep/prospect roster, deal, coaching score or
paywall, so it does not belong in the call analytics surface. The diarized
transcript and the grounded summarize_meeting() payload both live inline as
JSONB; the MVP meeting view reads one row.

Revision ID: 0041
Revises: 0038
Create Date: 2026-07-06

Note on numbering: main's head is `0038` (crm_delta), which was rebased to
sit on top of `0040` (down_revision "0040") when NUM-858's PR landed — so the
linear order is 0037 -> 0039 -> 0040 -> 0038, and this revision chains off
0038, the actual head, to keep a single head.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB

revision = "0041"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # PostgreSQL has no CREATE TYPE IF NOT EXISTS; use DO $$ to guard idempotently.
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE meetingstatus AS ENUM ('pending', 'transcribing', 'summarizing', 'done', 'error');
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
    """)

    # Use postgresql.ENUM(name=..., create_type=False) — NOT sa.Enum(...) — so
    # SQLAlchemy's _on_table_create event does not fire a second CREATE TYPE.
    op.create_table(
        "meetings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "uploaded_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("title", sa.VARCHAR(), nullable=True),
        sa.Column("recording_key", sa.VARCHAR(), nullable=True),
        sa.Column(
            "status",
            postgresql.ENUM(name="meetingstatus", create_type=False),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("language_detected", sa.VARCHAR(), nullable=True),
        sa.Column("language_confidence", sa.Float(), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("segments", JSONB, nullable=True),
        sa.Column("summary", JSONB, nullable=True),
        sa.Column("error_reason", sa.VARCHAR(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("processed_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )
    op.create_index("ix_meetings_workspace_id", "meetings", ["workspace_id"])


def downgrade() -> None:
    op.drop_index("ix_meetings_workspace_id", table_name="meetings")
    op.drop_table("meetings")
    op.execute("DROP TYPE IF EXISTS meetingstatus")
