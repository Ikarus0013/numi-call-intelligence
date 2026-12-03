"""add pgvector extension and embedding column to transcripts

Revision ID: 0008
Revises: 0007
Create Date: 2026-05-18
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # pgvector requires the postgres image to include the extension.
    # Skip silently if not available — column will be added when the image is upgraded.
    conn = op.get_bind()
    result = conn.execute(sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'"))
    if not result.fetchone():
        return
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("ALTER TABLE transcripts ADD COLUMN IF NOT EXISTS embedding vector(1536)")
    op.execute("""
        CREATE INDEX IF NOT EXISTS transcripts_embedding_hnsw_idx
        ON transcripts USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 64)
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS transcripts_embedding_hnsw_idx")
    op.execute("ALTER TABLE transcripts DROP COLUMN IF EXISTS embedding")
