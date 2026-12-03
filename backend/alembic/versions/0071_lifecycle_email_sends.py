"""lifecycle email send log + opt-out stamp (NUM-1740)

Additive-only, two pieces for the behavior-triggered email engine:

  * ``lifecycle_email_sends`` — one row per (user, sequence) dispatch with
    a UNIQUE (user_id, sequence_key): the idempotency guarantee that each
    lifecycle sequence reaches a user at most once, ever.
  * ``users.lifecycle_emails_opt_out_at`` — stamped by the signed one-click
    unsubscribe link carried in every lifecycle send; the engine excludes
    opted-out users at evaluation time.

No backfill. Downgrade drops both cleanly.

Revision ID: 0071
Revises: 0070
Create Date: 2026-11-05
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0071"
down_revision = "0070"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lifecycle_email_sends",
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
        sa.Column("sequence_key", sa.VARCHAR(), nullable=False),
        sa.Column(
            "delivered", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        sa.Column(
            "sent_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "user_id", "sequence_key", name="uq_lifecycle_send_user_sequence"
        ),
    )
    op.create_index(
        "ix_lifecycle_email_sends_workspace_id",
        "lifecycle_email_sends",
        ["workspace_id"],
    )
    op.add_column(
        "users",
        sa.Column(
            "lifecycle_emails_opt_out_at", sa.TIMESTAMP(timezone=True), nullable=True
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "lifecycle_emails_opt_out_at")
    op.drop_index(
        "ix_lifecycle_email_sends_workspace_id", table_name="lifecycle_email_sends"
    )
    op.drop_table("lifecycle_email_sends")
