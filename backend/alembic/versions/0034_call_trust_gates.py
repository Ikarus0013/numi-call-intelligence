"""calls: add V3 L0 trust-gate columns (NUM-844)

Additive only. Persists the L0 layer's per-call outputs:

  classified_call_type  -- engine classification (discovery/demo/negotiation/
                           internal/no_show/voicemail/other); distinct from
                           the user-supplied call_type enum
  call_type_confidence  -- classifier confidence [0, 1]
  scorability_verdict   -- "scorable" | "cannot_assess"
  scorability_reason    -- refusal reason token for cannot_assess calls

All nullable so existing rows remain valid without a backfill. New calls are
populated by the trust-gate pass in transcribe_call.

Revision ID: 0034
Revises: 0033
Create Date: 2026-06-10
"""

import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("calls", sa.Column("classified_call_type", sa.VARCHAR(), nullable=True))
    op.add_column("calls", sa.Column("call_type_confidence", sa.Float(), nullable=True))
    op.add_column("calls", sa.Column("scorability_verdict", sa.VARCHAR(), nullable=True))
    op.add_column("calls", sa.Column("scorability_reason", sa.VARCHAR(), nullable=True))


def downgrade() -> None:
    op.drop_column("calls", "scorability_reason")
    op.drop_column("calls", "scorability_verdict")
    op.drop_column("calls", "call_type_confidence")
    op.drop_column("calls", "classified_call_type")
