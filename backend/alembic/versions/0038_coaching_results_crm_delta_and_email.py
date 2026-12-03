"""coaching_results: add crm_snapshot, happy_ears_delta, grounded_follow_up_email (NUM-858)

Additive only. All three columns are nullable so existing rows remain valid
without a backfill.

- crm_snapshot: the CRMDeal dict fetched from HubSpot at coaching time.
  Persisted for auditability; used to reconstruct the delta on replay.
- happy_ears_delta: the happy-ears delta output (discrepancies + consistent fields).
- grounded_follow_up_email: the ledger-grounded email draft (subject + body + citations).

Revision ID: 0038
Revises: 0040
Create Date: 2026-06-11

NUM-864 chain repair: this revision originally pointed at 0037, but 0039
(deals) and 0040 (synthesis) merged first, also off 0037 — leaving main
with two alembic heads and a broken `upgrade head`. Repointed onto 0040
to restore the linear chain (0037 -> 0039 -> 0040 -> 0038). Numbering is
not chronological for this one revision; the id stays "0038" because the
id may already be applied in environments that ran it as a branch head.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0038"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("coaching_results", sa.Column("crm_snapshot", JSONB, nullable=True))
    op.add_column("coaching_results", sa.Column("happy_ears_delta", JSONB, nullable=True))
    op.add_column(
        "coaching_results",
        sa.Column("grounded_follow_up_email", JSONB, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("coaching_results", "grounded_follow_up_email")
    op.drop_column("coaching_results", "happy_ears_delta")
    op.drop_column("coaching_results", "crm_snapshot")
