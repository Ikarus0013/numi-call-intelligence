"""avv signatures ledger + workspace columns (NUM-412)

Captures in-product AVV (Auftragsverarbeitungsvereinbarung / Art. 28 GDPR DPA)
signatures collected during onboarding. Mirrors the consent-attestation pattern
shipped in 0019: denormalised columns on ``workspaces`` for fast "is this
workspace under a current AVV" checks, plus an append-only audit ledger row
per signature.

Revision ID: 0025
Revises: 0023
Create Date: 2026-06-01
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0025"
# NUM-702: chains directly to 0023. The "0024" the original PR #70 commit
# referenced was never created in alembic/versions/, which left
# `alembic upgrade head` failing with KeyError: '0024' and pinned the
# staging api container in a crash-restart loop for ~2 days. Skipping a
# revision number is harmless — alembic uses the string IDs, not sequential
# ints.
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column("avv_signed_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )
    op.add_column(
        "workspaces",
        sa.Column("avv_signed_version", sa.VARCHAR(), nullable=True),
    )
    op.add_column(
        "workspaces",
        sa.Column(
            "avv_signed_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )

    op.create_table(
        "avv_signatures",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "signed_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("avv_version", sa.VARCHAR(), nullable=False),
        sa.Column("locale", sa.VARCHAR(), nullable=False),
        sa.Column("ip_address", postgresql.INET(), nullable=True),
        sa.Column("user_agent", sa.VARCHAR(), nullable=True),
        sa.Column("pdf_object_key", sa.VARCHAR(), nullable=True),
        sa.Column("pdf_sha256", sa.VARCHAR(), nullable=True),
    )
    op.create_index(
        "ix_avv_signatures_workspace_id",
        "avv_signatures",
        ["workspace_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_avv_signatures_workspace_id", table_name="avv_signatures")
    op.drop_table("avv_signatures")
    op.drop_column("workspaces", "avv_signed_by_user_id")
    op.drop_column("workspaces", "avv_signed_version")
    op.drop_column("workspaces", "avv_signed_at")
