"""rubric template columns (NUM-431)

Adds:
- `workspaces.default_rubric_template_id VARCHAR NOT NULL DEFAULT 'generic_discovery'`.
  Owner picks this at onboarding; the run_v2_shadow pipeline reads it to
  resolve a `RubricTemplate` per call. Backfilled to `generic_discovery`
  for every existing workspace so the column is safely NOT NULL.
- `calls.rubric_template_id VARCHAR NULL`. Per-call override; NULL means
  fall back to the workspace default at coaching time.

Revision ID: 0018
Revises: 0017
Create Date: 2026-05-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # workspaces.default_rubric_template_id — add nullable first so the
    # backfill can populate before we flip to NOT NULL.
    op.add_column(
        "workspaces",
        sa.Column("default_rubric_template_id", sa.VARCHAR(), nullable=True),
    )
    op.execute(
        "UPDATE workspaces SET default_rubric_template_id = 'generic_discovery' "
        "WHERE default_rubric_template_id IS NULL"
    )
    op.alter_column(
        "workspaces",
        "default_rubric_template_id",
        existing_type=sa.VARCHAR(),
        nullable=False,
        server_default="generic_discovery",
    )

    # calls.rubric_template_id — nullable per-call override. NULL means
    # "use the workspace default at coaching time", so no backfill.
    op.add_column(
        "calls",
        sa.Column("rubric_template_id", sa.VARCHAR(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("calls", "rubric_template_id")
    op.drop_column("workspaces", "default_rubric_template_id")
