"""workspace_integration_interest table for onboarding step 5 (NUM-816)

Additive only. Stores integration-interest signals captured by the
onboarding wizard's "Where do your sales calls live?" chip grid: one
row per (workspace, tool slug). ``other_text`` holds the free-text of
the "Other" chip (max 100 chars, stored as-is, never fed to an LLM —
NUM-746). Demand ranking = distinct workspaces per tool_slug.

Revision ID: 0032
Revises: 0031
Create Date: 2026-06-10
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workspace_integration_interest",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("tool_slug", sa.VARCHAR(), nullable=False),
        sa.Column("other_text", sa.VARCHAR(100), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_workspace_integration_interest_workspace_id",
        "workspace_integration_interest",
        ["workspace_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_workspace_integration_interest_workspace_id",
        table_name="workspace_integration_interest",
    )
    op.drop_table("workspace_integration_interest")
