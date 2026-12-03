"""onboarding + paywall additive columns (NUM-598)

Additive-only migration for the NUM-399 onboarding flow:

- ``users.google_subject`` (unique, nullable): subject claim from Google
  OAuth used to bind a Google identity to an existing user.
- ``users.active_workspace_id`` (nullable FK → workspaces.id): the
  workspace the user is currently scoped into across requests.
- ``workspaces.paywall_enabled`` / ``calls_processed`` / ``first_call_at``
  / ``onboarded_at``: dormant-paywall counters per NUM-399 plan §6.

Note: an earlier draft of this migration also re-added
``rep_invites.workspace_id`` because the column was missing from an
older draft of 0017. The final 0017 creates that column (and its
``ix_rep_invites_workspace_id`` index) inline, so this migration no
longer touches ``rep_invites`` — running both against a fresh DB would
otherwise raise ``DuplicateColumn`` (NUM-688).

Revision ID: 0020
Revises: 0019
Create Date: 2026-05-29
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # users
    op.add_column(
        "users",
        sa.Column("google_subject", sa.VARCHAR(), nullable=True),
    )
    op.create_unique_constraint(
        "uq_users_google_subject", "users", ["google_subject"]
    )
    op.add_column(
        "users",
        sa.Column(
            "active_workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )

    # workspaces (dormant-paywall trio + onboarded marker)
    op.add_column(
        "workspaces",
        sa.Column(
            "paywall_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.add_column(
        "workspaces",
        sa.Column(
            "calls_processed",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "workspaces",
        sa.Column("first_call_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )
    op.add_column(
        "workspaces",
        sa.Column("onboarded_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("workspaces", "onboarded_at")
    op.drop_column("workspaces", "first_call_at")
    op.drop_column("workspaces", "calls_processed")
    op.drop_column("workspaces", "paywall_enabled")

    op.drop_column("users", "active_workspace_id")
    op.drop_constraint("uq_users_google_subject", "users", type_="unique")
    op.drop_column("users", "google_subject")
