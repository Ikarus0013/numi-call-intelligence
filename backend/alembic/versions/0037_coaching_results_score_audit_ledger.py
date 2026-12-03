"""coaching_results: add score_audit_ledger column (NUM-850)

Additive only. Persists the per-call score audit ledger produced by the
L4 tribunal: one entry per rubric criterion recording the cited evidence,
the rubric line, the rater's decision, any mechanical sanitizer
intervention, the critic's verdict, and the final points — plus
pre-critic vs final scores and downgrade telemetry.

Nullable so all existing rows remain valid without a backfill.

Revision ID: 0037
Revises: 0036
Create Date: 2026-06-10
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "coaching_results", sa.Column("score_audit_ledger", JSONB, nullable=True)
    )


def downgrade() -> None:
    op.drop_column("coaching_results", "score_audit_ledger")
