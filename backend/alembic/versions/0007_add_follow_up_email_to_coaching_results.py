"""add follow_up_email columns to coaching_results

Revision ID: 0007
Revises: 0006
Create Date: 2026-05-18
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("coaching_results", sa.Column("follow_up_email_subject", sa.String(), nullable=True))
    op.add_column("coaching_results", sa.Column("follow_up_email_body", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("coaching_results", "follow_up_email_body")
    op.drop_column("coaching_results", "follow_up_email_subject")
