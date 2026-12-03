"""add practice_sessions table

Revision ID: 0004
Revises: 0003
Create Date: 2026-05-14
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "practice_sessions",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "rep_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("reps.id"),
            nullable=False,
        ),
        sa.Column("persona", JSONB, nullable=False),
        sa.Column("messages", JSONB, nullable=False, server_default="[]"),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("coaching", JSONB, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_practice_sessions_rep_id", "practice_sessions", ["rep_id"])


def downgrade() -> None:
    op.drop_index("ix_practice_sessions_rep_id", table_name="practice_sessions")
    op.drop_table("practice_sessions")
