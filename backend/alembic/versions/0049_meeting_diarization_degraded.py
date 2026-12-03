"""add meetings.diarization_degraded (NUM-1193)

SProj3 B4: when diarization fails, `process_meeting` falls open and labels
every segment "Speaker 1", then finishes the meeting as a normal `done` row.
Nothing distinguished that degraded transcript from a genuine one-speaker
recording — NUM-1182 only added a process-lifetime log counter. This column is
the durable per-meeting signal: set in the fall-open branch, cleared by any
pass where diarization succeeds, and surfaced on the meeting view, the read
API and the MCP transcript.

Existing rows default to false; historic fall-opens (pre-NUM-1182 missing
HUGGINGFACE_TOKEN) cannot be reconstructed retroactively, and a re-run of an
affected meeting re-evaluates the flag honestly.

Revision ID: 0049
Revises: 0048
Create Date: 2026-07-24
"""

import sqlalchemy as sa
from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "meetings",
        sa.Column(
            "diarization_degraded",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("meetings", "diarization_degraded")
