"""coaching_results.synthesis JSONB (NUM-854, L5 synthesis layer)

Additive only: one nullable JSONB column holding the per-call synthesis
payload — ONE priority coaching point (citation + severity + rubric
anchor + should-have-said replay), ranked remaining findings, praise
budget, and own-best/team-median baselines. NULL on every row processed
before L5 existed.

Revision ID: 0040
Revises: 0039
Create Date: 2026-06-11

Note on numbering: 0039 is main's head at branch time. The open NUM-858
PR (#196) still carries an unmerged 0038 with down_revision 0037; that
PR has to rebase its down_revision onto whatever head it lands on —
this revision chains linearly off 0039.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "coaching_results",
        sa.Column("synthesis", JSONB, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("coaching_results", "synthesis")
