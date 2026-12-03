"""add no_speech to meetingstatus enum (NUM-1157)

Silence-hallucination guard: on silent / near-silent / wrong-source audio
Whisper emits phantom phrases ("Thank you.") rather than an empty transcript,
and those were being summarised as a real meeting. `process_meeting` now
detects the artefact and stops at a terminal `no_speech` state instead of
fabricating a summary. This adds that enum value.

Additive only. PostgreSQL cannot ADD VALUE inside a transaction, so we COMMIT
the migration's transaction first (same pattern as 0010/0005 callsource adds).
Removing an enum value is unsupported, so downgrade is a no-op.

Revision ID: 0047
Revises: 0046
Create Date: 2026-07-15
"""

from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # PostgreSQL requires committing before ALTER TYPE ... ADD VALUE.
    op.execute("COMMIT")
    op.execute("ALTER TYPE meetingstatus ADD VALUE IF NOT EXISTS 'no_speech'")


def downgrade() -> None:
    # PostgreSQL does not support removing enum values; downgrade is a no-op.
    pass
