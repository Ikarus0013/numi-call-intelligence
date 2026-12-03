import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class CalendarEventAttendee(Base):
    """NUM-1276: the candidate-name pool for one auto-joined calendar event.

    When the auto-dispatch poller (NUM-1251) spawns a bot for an event, it also
    snapshots that event's attendees here — one row per attendee, carrying the
    Google ``displayName`` the calendar sync otherwise drops. The recording that
    lands from that bot is bound to the event via ``BotInvite.google_event_id``
    (NUM-1176 binds capture -> invite; the invite carries the event id), so the
    manual naming UI (NUM-1275) can join a landed recording to this pool and
    offer real human names instead of the diarizer's ``Speaker 1..N`` labels.
    It also enables 1:1 deterministic auto-naming (a single-attendee external
    call has exactly one candidate). It is a naming *pool*, not per-turn
    attribution — it says who was invited, not who spoke when.

    Keyed ``(connection_id, google_event_id, email)`` so re-snapshotting the same
    event is idempotent. Workspace-scoped like its parent connection so the
    NUM-457 scope guard covers it; ``connection_id`` CASCADE-deletes with the
    connection because a pool is meaningless without the calendar it came from.
    """

    __tablename__ = "calendar_event_attendees"
    __workspace_scoped__ = True

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("google_calendar_connections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Google Calendar event id. Opaque; unique per calendar, not globally. The
    # read path (naming UI) reaches it via BotInvite.google_event_id, so the
    # (workspace_id, google_event_id) index below is what that lookup rides.
    google_event_id: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    # Attendee email — always present (Google never lists an attendee without one)
    # and the stable identity we dedup the pool on.
    email: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    # The Google ``displayName``. Nullable: many invitees have no display name
    # set, in which case the naming UI falls back to the email's local part.
    display_name: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True),
        server_default=sa.func.now(),
        onupdate=sa.func.now(),
        nullable=False,
    )

    __table_args__ = (
        sa.UniqueConstraint(
            "connection_id",
            "google_event_id",
            "email",
            name="uq_calendar_event_attendee_connection_event_email",
        ),
        sa.Index(
            "ix_calendar_event_attendees_workspace_event",
            "workspace_id",
            "google_event_id",
        ),
    )
