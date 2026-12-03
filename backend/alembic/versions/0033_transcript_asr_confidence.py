"""transcripts: add ASR confidence + language confidence columns (NUM-845)

Additive only. Persists the per-call aggregated confidence signals that the
V3 L0 trust gate needs:

  asr_mean_confidence   -- mean(exp(avg_logprob)) across all segments
  asr_min_confidence    -- min(exp(avg_logprob)) across all segments
  language_confidence   -- faster-whisper language-detection probability

All three are nullable so existing rows remain valid without a backfill.
New transcriptions populate all three at write time.

Revision ID: 0033
Revises: 0032
Create Date: 2026-06-10
"""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("transcripts", sa.Column("asr_mean_confidence", sa.Float(), nullable=True))
    op.add_column("transcripts", sa.Column("asr_min_confidence", sa.Float(), nullable=True))
    op.add_column("transcripts", sa.Column("language_confidence", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("transcripts", "language_confidence")
    op.drop_column("transcripts", "asr_min_confidence")
    op.drop_column("transcripts", "asr_mean_confidence")
