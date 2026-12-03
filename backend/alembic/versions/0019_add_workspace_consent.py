"""workspace consent attestation + ledger (NUM-583)

GDPR-style consent gate for the call-intel workspace. Owners must attest
to a versioned copy before any workspace-scoped route returns 200. The
attestation is captured both as a denormalised pair of columns on the
workspace (read-hot for the gate middleware) and as an append-only
`consent_attestations` ledger row (audit trail).

Revision ID: 0019
Revises: 0018
Create Date: 2026-05-29
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column(
            "consent_attested",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "workspaces",
        sa.Column("consent_attested_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )
    op.add_column(
        "workspaces",
        sa.Column(
            "consent_attested_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "workspaces",
        sa.Column("consent_copy_version", sa.VARCHAR(), nullable=True),
    )

    op.create_table(
        "consent_attestations",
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
            "attested_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("copy_version", sa.VARCHAR(), nullable=False),
        sa.Column("locale", sa.VARCHAR(), nullable=False),
        sa.Column("ip_address", postgresql.INET(), nullable=True),
        sa.Column("user_agent", sa.VARCHAR(), nullable=True),
    )
    op.create_index(
        "ix_consent_attestations_workspace_id",
        "consent_attestations",
        ["workspace_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_consent_attestations_workspace_id", table_name="consent_attestations"
    )
    op.drop_table("consent_attestations")
    op.drop_column("workspaces", "consent_copy_version")
    op.drop_column("workspaces", "consent_attested_by_user_id")
    op.drop_column("workspaces", "consent_attested_at")
    op.drop_column("workspaces", "consent_attested")
