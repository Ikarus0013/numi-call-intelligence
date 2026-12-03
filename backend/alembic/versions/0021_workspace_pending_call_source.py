"""workspace pending_call_source for onboarding wizard (NUM-611)

Single additive column to remember the call source the workspace
selected at step 4 of the onboarding wizard
(``aircall`` / ``hubspot_calls`` / ``manual_upload``). For OAuth
sources this records the user's intent until the OAuth callback
lands; for ``manual_upload`` it is a finalized choice. NULL means
the user clicked "I'll do this later" and no source is selected
yet — paywall remains dormant.

Revision ID: 0021
Revises: 0020
Create Date: 2026-05-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column("pending_call_source", sa.VARCHAR(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("workspaces", "pending_call_source")
