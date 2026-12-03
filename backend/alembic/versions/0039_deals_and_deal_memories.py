"""deals + deal_memories tables, calls.deal_id (NUM-857)

Additive only. calls.deal_id is nullable with ON DELETE SET NULL so
existing rows remain valid and deleting a deal never deletes calls.

- deals: explicit grouping of calls into one opportunity.
- deal_memories: one row per deal holding the L6 cross-call artifacts
  (claim_ledger, contradictions, what_changed, promise_ledger), rebuilt
  deterministically from per-call event timelines.

Revision ID: 0039
Revises: 0037
Create Date: 2026-06-11

Note on numbering: 0037 is main's head at branch time. Revision id 0039
is deliberately skipped ahead because the open NUM-858 PR (#196) carries
an unmerged 0038 — whichever PR lands second only has to bump its
down_revision, with no filename collision.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0039"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "deals",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("name", sa.VARCHAR, nullable=False),
        sa.Column("crm_deal_id", sa.VARCHAR, nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP, server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_table(
        "deal_memories",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "deal_id",
            UUID(as_uuid=True),
            sa.ForeignKey("deals.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("built_from_call_ids", JSONB, nullable=False),
        sa.Column("claim_ledger", JSONB, nullable=False),
        sa.Column("contradictions", JSONB, nullable=False),
        sa.Column("what_changed", JSONB, nullable=False),
        sa.Column("promise_ledger", JSONB, nullable=False),
        sa.Column(
            "created_at", sa.TIMESTAMP, server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP, server_default=sa.func.now(), nullable=False
        ),
    )
    op.add_column(
        "calls",
        sa.Column(
            "deal_id",
            UUID(as_uuid=True),
            sa.ForeignKey("deals.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_calls_deal_id", "calls", ["deal_id"])


def downgrade() -> None:
    op.drop_index("ix_calls_deal_id", table_name="calls")
    op.drop_column("calls", "deal_id")
    op.drop_table("deal_memories")
    op.drop_table("deals")
