"""add workspace_id to transcripts (NUM-396)

Completes the multi-tenant schema. `transcripts` holds the full call
text + segments (personal data) but was the one tenant-owned table that
NUM-454 left without a `workspace_id`: it was protected only transitively
via the parent `calls` row. NUM-396 requires every personal-data table to
carry `workspace_id` so the repo-layer scope guard (NUM-457) can enforce
isolation directly rather than relying on callers always joining through
`calls`.

Shape matches the sibling owned tables (`calls`, `coaching_results`,
`practice_sessions`) stamped in 0014: nullable add -> backfill from the
parent call -> NOT NULL + FK (ON DELETE CASCADE) + index.

Backfill source: `calls.workspace_id`. Every transcript has a NOT NULL
`call_id` FK into `calls`, and `calls.workspace_id` is NOT NULL after
0014, so the backfill covers 100% of rows. The migration asserts no NULL
remains before applying NOT NULL so a bad state fails loudly instead of
silently.

Revision ID: 0015
Revises: 0014
Create Date: 2026-05-26
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "transcripts",
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=True),
    )

    # Backfill every transcript from its parent call's workspace.
    op.execute(
        """
        UPDATE transcripts t
        SET workspace_id = c.workspace_id
        FROM calls c
        WHERE c.id = t.call_id
        """
    )

    # Fail loudly if any transcript was left unstamped (would mean an
    # orphan transcript or a NULL calls.workspace_id, both invariant
    # violations after 0014).
    bind = op.get_bind()
    orphan_count = bind.execute(
        sa.text("SELECT count(*) FROM transcripts WHERE workspace_id IS NULL")
    ).scalar()
    if orphan_count:
        raise RuntimeError(
            f"{orphan_count} transcript row(s) have no workspace_id after "
            "backfill; refusing to apply NOT NULL. Investigate orphaned "
            "transcripts or NULL calls.workspace_id before re-running."
        )

    op.alter_column("transcripts", "workspace_id", nullable=False)
    op.create_foreign_key(
        "fk_transcripts_workspace_id",
        "transcripts",
        "workspaces",
        ["workspace_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_transcripts_workspace_id", "transcripts", ["workspace_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_transcripts_workspace_id", table_name="transcripts")
    op.drop_constraint(
        "fk_transcripts_workspace_id", "transcripts", type_="foreignkey"
    )
    op.drop_column("transcripts", "workspace_id")
