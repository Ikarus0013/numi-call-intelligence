"""unique auto-dispatch dedup index + nullable bot_invite session_id (NUM-1255)

Hardening on top of the auto-dispatch poller (NUM-1251 / 0052, parent NUM-1245).
Closes the spawn-before-commit double-dispatch window:

1. The 0052 dedup index was NON-unique — dedup was check-then-write only, so two
   ticks racing (or a tick whose post-spawn commit fails and loses the row) could
   each pass the "already dispatched?" check and spawn a second bot into the same
   meeting. Replace it with a UNIQUE partial index on
   ``(workspace_id, google_event_id) WHERE google_event_id IS NOT NULL``. The
   dispatcher now reserves the invite row (committed) BEFORE the spawn, so the
   reservation survives a failed post-spawn commit and the next tick dedups on it;
   the UNIQUE index makes the concurrent-tick race fail closed (the loser hits an
   IntegrityError, backs off, and never spawns). Human "invite Numi" pastes carry
   no ``google_event_id`` so the partial predicate leaves them untouched.

2. ``bot_invites.session_id`` becomes nullable. The reservation row is written
   before the orchestrator returns a session id, so the column must accept NULL
   for the (brief) reserved-but-not-yet-spawned window. Every finished dispatch
   and every human invite still sets it; the status poller skips a NULL-session
   row instead of polling a non-existent session.

Revision ID: 0053
Revises: 0052
Create Date: 2026-07-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Swap the non-unique dedup index (0052) for a UNIQUE one. Same columns and
    # partial predicate, so the dedup lookup stays as cheap; the constraint is
    # what makes a double-dispatch race fail closed at the DB.
    op.drop_index(
        "ix_bot_invites_workspace_google_event",
        table_name="bot_invites",
    )
    op.create_index(
        "uq_bot_invites_workspace_google_event",
        "bot_invites",
        ["workspace_id", "google_event_id"],
        unique=True,
        postgresql_where=sa.text("google_event_id IS NOT NULL"),
    )
    # Reserve-before-spawn writes the row before the orchestrator hands back a
    # session id, so the column has to accept NULL for that window.
    op.alter_column(
        "bot_invites",
        "session_id",
        existing_type=sa.VARCHAR(),
        nullable=True,
    )


def downgrade() -> None:
    # Any reservation rows that never got a session id would block the NOT NULL
    # restore; blank them first (they are dead reservations, not live sessions).
    op.execute("UPDATE bot_invites SET session_id = '' WHERE session_id IS NULL")
    op.alter_column(
        "bot_invites",
        "session_id",
        existing_type=sa.VARCHAR(),
        nullable=False,
    )
    op.drop_index(
        "uq_bot_invites_workspace_google_event",
        table_name="bot_invites",
    )
    op.create_index(
        "ix_bot_invites_workspace_google_event",
        "bot_invites",
        ["workspace_id", "google_event_id"],
        postgresql_where=sa.text("google_event_id IS NOT NULL"),
    )
