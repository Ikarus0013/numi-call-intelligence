"""add bant_coverage_score and demo_engagement_score to coaching_results

Revision ID: 0009
Revises: 0008
Create Date: 2026-05-18
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("coaching_results", sa.Column("bant_coverage_score", sa.Integer(), nullable=True))
    op.add_column("coaching_results", sa.Column("demo_engagement_score", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("coaching_results", "demo_engagement_score")
    op.drop_column("coaching_results", "bant_coverage_score")
