"""integration_requests demand-capture table (NUM-1364)

Per-user integration requests for the /meet/integrations Discover catalog.
Exactly one of tool_key / other_url is set; (workspace_id, user_id, tool_key)
is unique so a member's repeat request is idempotent instead of inflating the
count. other_url rows have tool_key NULL, which Postgres treats as distinct in
the unique index — multiple "tool we missed" submissions per user are allowed
by design.

Revision ID: 0058
Revises: 0056, 0057 (merge point — main's chain branched at 0055 into 0056
reembed and 0057 capture-nonce; this revision unifies the two heads so
``alembic upgrade head`` resolves again)
Create Date: 2026-08-05
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0058"
down_revision = ("0056", "0057")
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "integration_requests",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("tool_key", sa.VARCHAR(64), nullable=True),
        sa.Column("other_url", sa.TEXT(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "user_id",
            "tool_key",
            name="uq_integration_requests_ws_user_tool",
        ),
        sa.CheckConstraint(
            "(tool_key IS NULL) <> (other_url IS NULL)",
            name="ck_integration_requests_exactly_one_kind",
        ),
    )
    op.create_index(
        "ix_integration_requests_workspace_id",
        "integration_requests",
        ["workspace_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_integration_requests_workspace_id", table_name="integration_requests"
    )
    op.drop_table("integration_requests")
