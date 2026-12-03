"""add deal_intelligence to coaching_results and crm_engagement_id to calls

Revision ID: 0011
Revises: 0010
Create Date: 2026-05-18
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("coaching_results", sa.Column("deal_intelligence", JSONB(), nullable=True))
    op.add_column("calls", sa.Column("crm_engagement_id", sa.VARCHAR(), nullable=True))


def downgrade() -> None:
    op.drop_column("calls", "crm_engagement_id")
    op.drop_column("coaching_results", "deal_intelligence")
