"""meeting_api_tokens.scope (NUM-1123, write-capable bot upload token)

Additive only: a single `scope` VARCHAR on `meeting_api_tokens`, default
"read", so every existing NUM-1066 token stays read-only. "write"-scoped
tokens (prefix `numi_rw_`) are the credential the Vexa capture bot (NUM-1118)
holds to POST audio to `/meetings/upload`; the read-only MCP surface never
accepts them and the upload path never accepts a read token.

Revision ID: 0045
Revises: 0044
Create Date: 2026-07-10
"""

import sqlalchemy as sa
from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "meeting_api_tokens",
        sa.Column(
            "scope",
            sa.VARCHAR(),
            nullable=False,
            server_default="read",
        ),
    )


def downgrade() -> None:
    op.drop_column("meeting_api_tokens", "scope")
