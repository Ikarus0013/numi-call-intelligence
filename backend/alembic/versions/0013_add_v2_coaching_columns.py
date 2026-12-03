"""add v2 coaching pipeline columns to coaching_results (NUM-336)

Phase −1 scaffolding: add the v2-only columns as nullable so v1 rows
remain valid and the rollback path is a single downgrade step. All
existing columns are untouched.

Revision ID: 0013
Revises: 0012
Create Date: 2026-05-19
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("coaching_results", sa.Column("event_timeline", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("coaching_results", sa.Column("metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("coaching_results", sa.Column("rubrics", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("coaching_results", sa.Column("critic_deltas", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("coaching_results", sa.Column("confidence", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("coaching_results", sa.Column("review_required", sa.Boolean(), nullable=True))
    op.add_column("coaching_results", sa.Column("priority_coaching", sa.Text(), nullable=True))
    op.add_column("coaching_results", sa.Column("pipeline_version", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("coaching_results", "pipeline_version")
    op.drop_column("coaching_results", "priority_coaching")
    op.drop_column("coaching_results", "review_required")
    op.drop_column("coaching_results", "confidence")
    op.drop_column("coaching_results", "critic_deltas")
    op.drop_column("coaching_results", "rubrics")
    op.drop_column("coaching_results", "metrics")
    op.drop_column("coaching_results", "event_timeline")
