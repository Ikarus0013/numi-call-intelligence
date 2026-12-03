"""create reps, calls, transcripts, and coaching_results tables

Revision ID: 0001
Revises:
Create Date: 2026-05-11
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql  # used for UUID/JSONB column types below

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # PostgreSQL has no CREATE TYPE IF NOT EXISTS; use DO $$ to guard idempotently.
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE reprole AS ENUM ('manager', 'rep');
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
    """)
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE callsource AS ENUM ('hubspot', 'manual_upload');
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
    """)
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE callstatus AS ENUM ('pending', 'transcribing', 'analyzing', 'done', 'error');
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
    """)

    # Use postgresql.ENUM(name=..., create_type=False) — NOT sa.Enum(...) — so that
    # SQLAlchemy's _on_table_create event does not fire a second CREATE TYPE.
    op.create_table(
        "reps",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("email", sa.VARCHAR(), nullable=False, unique=True),
        sa.Column("name", sa.VARCHAR(), nullable=False),
        sa.Column("role", postgresql.ENUM(name="reprole", create_type=False), nullable=False),
        sa.Column("hashed_password", sa.VARCHAR(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(), server_default=sa.text("now()"), nullable=False),
    )

    op.create_table(
        "calls",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("rep_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("reps.id"), nullable=True),
        sa.Column("source", postgresql.ENUM(name="callsource", create_type=False), nullable=False),
        sa.Column("recording_url", sa.VARCHAR(), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("call_date", sa.TIMESTAMP(), nullable=True),
        sa.Column("prospect_type", sa.VARCHAR(), nullable=True),
        sa.Column(
            "status",
            postgresql.ENUM(name="callstatus", create_type=False),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("created_at", sa.TIMESTAMP(), server_default=sa.text("now()"), nullable=False),
    )

    op.create_table(
        "transcripts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "call_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("calls.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("language", sa.VARCHAR(), nullable=False, server_default="de"),
        sa.Column("full_text", sa.Text(), nullable=False),
        sa.Column("segments", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(), server_default=sa.text("now()"), nullable=False),
    )

    op.create_table(
        "coaching_results",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "call_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("calls.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("overall_score", sa.Integer(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("strengths", postgresql.JSONB(), nullable=False),
        sa.Column("improvements", postgresql.JSONB(), nullable=False),
        sa.Column("objection_handling_score", sa.Integer(), nullable=False),
        sa.Column("discovery_score", sa.Integer(), nullable=False),
        sa.Column("issue_tags", postgresql.JSONB(), nullable=False),
        sa.Column("raw_claude_response", sa.Text(), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(), server_default=sa.text("now()"), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("coaching_results")
    op.drop_table("transcripts")
    op.drop_table("calls")
    op.drop_table("reps")
    bind = op.get_bind()
    postgresql.ENUM(name="callstatus", create_type=False).drop(bind, checkfirst=True)
    postgresql.ENUM(name="callsource", create_type=False).drop(bind, checkfirst=True)
    postgresql.ENUM(name="reprole", create_type=False).drop(bind, checkfirst=True)
