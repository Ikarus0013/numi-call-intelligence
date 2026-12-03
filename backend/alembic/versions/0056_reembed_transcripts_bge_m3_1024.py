"""re-dimension transcripts.embedding to 1024 for self-hosted bge-m3

NUM-1049: the insights manager-RAG path moves off OpenAI text-embedding-3-small
(1536-dim, US) to a self-hosted in-EU bge-m3 server (1024-dim). The pgvector
column and HNSW index must match the new dimension. Any vectors written under
the old model are dimension-incompatible AND semantically incomparable, so we
drop the column outright and recreate it empty; the NUM-1049 re-index script
(scripts/reindex_embeddings.py) then backfills every transcript on the new
model. Rows stay searchable-as-empty in the meantime (insights.py filters on
`embedding IS NOT NULL`).

Revision ID: 0056
Revises: 0055
Create Date: 2026-07-03

NOTE on the revision number: this migration was originally authored as ``0041``
off ``0038``, but ~224 commits landed on main since (meetings, calendar
auto-join, speaker names …) and the head advanced to ``0055``. Renumbered to
``0056`` / down_revision ``0055`` on rebase so it chains off the current single
head instead of re-forking it or colliding with the real ``0041_meetings``.
"""

import sqlalchemy as sa
from alembic import op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Mirror 0008's guard: if pgvector isn't available in the image, the column
    # never existed there, so there's nothing to re-dimension. No-op cleanly.
    conn = op.get_bind()
    result = conn.execute(sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'"))
    if not result.fetchone():
        return
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("DROP INDEX IF EXISTS transcripts_embedding_hnsw_idx")
    op.execute("ALTER TABLE transcripts DROP COLUMN IF EXISTS embedding")
    op.execute("ALTER TABLE transcripts ADD COLUMN embedding vector(1024)")
    op.execute("""
        CREATE INDEX IF NOT EXISTS transcripts_embedding_hnsw_idx
        ON transcripts USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 64)
    """)


def downgrade() -> None:
    conn = op.get_bind()
    result = conn.execute(sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'"))
    if not result.fetchone():
        return
    op.execute("DROP INDEX IF EXISTS transcripts_embedding_hnsw_idx")
    op.execute("ALTER TABLE transcripts DROP COLUMN IF EXISTS embedding")
    op.execute("ALTER TABLE transcripts ADD COLUMN embedding vector(1536)")
    op.execute("""
        CREATE INDEX IF NOT EXISTS transcripts_embedding_hnsw_idx
        ON transcripts USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 64)
    """)
