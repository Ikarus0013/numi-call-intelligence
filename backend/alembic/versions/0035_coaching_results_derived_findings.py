"""coaching_results: add derived_findings column (NUM-848)

Additive only. Persists the output of the deterministic derived-detection
pass (Phase 1.5 of the V3 shadow pipeline). Each element is a detection
finding with detection_type, severity, summary, cited_event_ids, and metadata.

Nullable so all existing rows remain valid without a backfill.

Revision ID: 0035
Revises: 0034
Create Date: 2026-06-10
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("coaching_results", sa.Column("derived_findings", JSONB, nullable=True))


def downgrade() -> None:
    op.drop_column("coaching_results", "derived_findings")
