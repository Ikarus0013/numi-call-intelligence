"""meetings.is_sample flag (NUM-1101, onboarding hero)

Additive only: a single boolean `is_sample` on `meetings`, default false. Marks
the one pre-seeded "Sample meeting" every new meeting-assistant workspace gets
so a first-timer sees a real transcript + summary before uploading anything.
The UI badges it "Sample"; the provisioner (services/meeting_sample.py) uses a
deterministic uuid5 id to stay idempotent (one sample per workspace).

Revision ID: 0044
Revises: 0043
Create Date: 2026-07-09
"""

import sqlalchemy as sa
from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "meetings",
        sa.Column(
            "is_sample",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("meetings", "is_sample")
