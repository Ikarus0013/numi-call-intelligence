"""data exports ledger (NUM-696)

GDPR Article 15 right-of-access requests. One row per requested export;
the worker (deferred follow-up) flips rows pending → building → ready
and stamps `object_key` + `expires_at`.

Revision ID: 0026
Revises: 0025
Create Date: 2026-06-03
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    data_export_status = postgresql.ENUM(
        "pending", "building", "ready", "expired", "failed",
        name="dataexportstatus",
        create_type=False,
    )
    data_export_status.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "data_exports",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "rep_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "status",
            data_export_status,
            nullable=False,
            server_default="pending",
        ),
        sa.Column("object_key", sa.Text(), nullable=True),
        sa.Column("byte_size", sa.BigInteger(), nullable=True),
        sa.Column("sha256", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("ready_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("expires_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
    )
    op.create_index("ix_data_exports_rep_id", "data_exports", ["rep_id"])


def downgrade() -> None:
    op.drop_index("ix_data_exports_rep_id", table_name="data_exports")
    op.drop_table("data_exports")
    sa.Enum(name="dataexportstatus").drop(op.get_bind(), checkfirst=True)
