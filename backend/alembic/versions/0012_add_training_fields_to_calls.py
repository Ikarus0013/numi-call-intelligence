"""add training fields to calls table

Revision ID: 0012
Revises: 0011
Create Date: 2026-05-18
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("calls", sa.Column("is_training_call", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("calls", sa.Column("training_category", sa.VARCHAR(), nullable=True))
    op.add_column("calls", sa.Column("training_title", sa.VARCHAR(), nullable=True))
    op.add_column(
        "calls",
        sa.Column(
            "uploaded_by_rep_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("reps.id"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("calls", "uploaded_by_rep_id")
    op.drop_column("calls", "training_title")
    op.drop_column("calls", "training_category")
    op.drop_column("calls", "is_training_call")
