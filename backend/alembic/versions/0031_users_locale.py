"""users.locale (NUM-756)

Settings IA ships a Profile section with a DE/EN language toggle. The
preference needs to persist across devices, not just in the
NEXT_LOCALE cookie, so a single VARCHAR(2) column is added to users.

Additive only — nullable with no server default, so existing rows
backfill to NULL. The frontend treats NULL as "fall back to the
NEXT_LOCALE cookie (default 'de')", which preserves current behavior
for every user who has not yet visited /settings.

Revision ID: 0031
Revises: 0030
Create Date: 2026-06-05
"""

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("locale", sa.VARCHAR(length=2), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("users", "locale")
