"""calls: add trust_gate_metadata column (NUM-862, D6)

Additive only. Persists the L0 gate-input dict at analysis time
(language_detected, asr_mean_confidence, speaker_count,
prospect_talk_seconds, all_speakers_same_company, plus gates_skipped)
so the refusal card can show what the gate *actually saw* instead of a
read-time recomputation.

Nullable so all pre-migration rows remain valid without a backfill;
the API omits `trust_gates.metadata` when the column is NULL.

Revision ID: 0036
Revises: 0035
Create Date: 2026-06-10
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("calls", sa.Column("trust_gate_metadata", JSONB, nullable=True))


def downgrade() -> None:
    op.drop_column("calls", "trust_gate_metadata")
