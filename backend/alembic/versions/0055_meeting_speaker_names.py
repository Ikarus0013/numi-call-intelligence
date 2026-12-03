"""manual speaker-naming overlay on meetings (NUM-1275)

Post-hoc speaker naming for the meeting-assistant surface. The NUM-1272 spike
established that the upload / tab-recorder capture path carries NO in-meeting
roster signal and none is recoverable (audio only, no DOM), so automatic
per-turn naming is not feasible there — the only way a "Speaker N" acoustic
label becomes "Ruben" is a user typing it in afterwards.

Adds a nullable ``meetings.speaker_names`` JSONB column holding a
``{"Speaker 1": "Ruben"}`` overlay. Deliberately a separate column, not a
rewrite of ``segments``/``summary``: a re-run (NUM-1160) regenerates both from
the raw audio and would wipe any names baked into them, and rewriting the
grounded verbatim quotes in the summary would break their copied-from-transcript
guarantee. The overlay is applied at read time and survives re-runs untouched.

Revision ID: 0055
Revises: 0054
Create Date: 2026-07-30
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "meetings",
        sa.Column("speaker_names", JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("meetings", "speaker_names")
