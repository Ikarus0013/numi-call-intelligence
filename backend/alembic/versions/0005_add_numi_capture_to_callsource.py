"""add numi_capture to callsource enum

Revision ID: 0005
Revises: 0004
Create Date: 2026-05-14
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # PostgreSQL requires committing before ALTER TYPE
    op.execute("COMMIT")
    op.execute("ALTER TYPE callsource ADD VALUE IF NOT EXISTS 'numi_capture'")


def downgrade() -> None:
    # PostgreSQL does not support removing enum values; downgrade is a no-op.
    pass
