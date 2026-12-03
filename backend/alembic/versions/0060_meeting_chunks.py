"""meeting_chunks: per-passage vector corpus for Chat retrieval

NUM-1378 (prerequisite for NUM-1366 Chat). Meetings had no embedding store —
the only pgvector column lives on ``transcripts`` (FK'd to ``calls``, the
insights RAG), not on meetings. This creates the meeting-scoped chunk table so
the flagship Chat surface can run bge-m3 top-k over the caller's own meetings.

The ``embedding vector(1024)`` column + HNSW index are added via guarded
``op.execute`` (mirroring 0056): on a DB image without pgvector the base table
still exists and rows are simply never searchable (retrieval filters
``embedding IS NOT NULL``), so this migration is safe on any image. Prod now
runs the pgvector-enabled image (NUM-1326 / PR #506), so the column lands there.

Revision ID: 0059
Revises: 0057
Create Date: 2026-08-05

NOTE on numbering: chains off ``0057`` (the chat surface, NUM-1369, that this
work extends) — the head on this branch. ``0058_integration_requests`` (NUM-1364)
landed in parallel on main off the same region, so when both reach main alembic
will show two heads and needs a one-line merge revision to heal the fork (same
as NUM-1364 did). Kept linear on this branch (down_revision must be a revision
present here) so the staging deploy from this PR applies cleanly.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0060"
down_revision = "0059"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "meeting_chunks",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "meeting_id",
            UUID(as_uuid=True),
            sa.ForeignKey("meetings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("ts_start", sa.Float(), nullable=True),
        sa.Column("ts_end", sa.Float(), nullable=True),
        sa.Column("speaker", sa.VARCHAR(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "meeting_id", "ordinal", name="uq_meeting_chunks_meeting_ordinal"
        ),
    )
    op.create_index(
        "ix_meeting_chunks_workspace_id", "meeting_chunks", ["workspace_id"]
    )
    op.create_index("ix_meeting_chunks_meeting_id", "meeting_chunks", ["meeting_id"])

    # Vector column + ANN index only where pgvector is available (mirror 0056).
    conn = op.get_bind()
    has_vector = conn.execute(
        sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
    ).fetchone()
    if not has_vector:
        return
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("ALTER TABLE meeting_chunks ADD COLUMN embedding vector(1024)")
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS meeting_chunks_embedding_hnsw_idx
        ON meeting_chunks USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 64)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS meeting_chunks_embedding_hnsw_idx")
    op.drop_index("ix_meeting_chunks_meeting_id", table_name="meeting_chunks")
    op.drop_index("ix_meeting_chunks_workspace_id", table_name="meeting_chunks")
    op.drop_table("meeting_chunks")
