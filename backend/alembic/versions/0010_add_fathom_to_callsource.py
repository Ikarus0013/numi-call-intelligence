"""add fathom to callsource enum

Revision ID: 0010
Revises: 0009
Create Date: 2026-05-18
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # PostgreSQL requires committing before ALTER TYPE
    op.execute("COMMIT")
    op.execute("ALTER TYPE callsource ADD VALUE IF NOT EXISTS 'fathom'")


def downgrade() -> None:
    # PostgreSQL does not support removing enum values; downgrade is a no-op.
    pass
