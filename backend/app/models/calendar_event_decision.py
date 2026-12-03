import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class CalendarEventDecision(Base):
    """NUM-1250: an explicit per-event auto-join override the user set.

    The scope rule (``google_calendar_connections.auto_join_scope``) decides the
    common case; this table records the exceptions — "always join this one" or
    "never join this one" — keyed ``(connection_id, google_event_id)``. It is
    the materialized source for the ``overrides`` argument of
    :func:`app.services.calendar_autojoin.should_join`, where an explicit
    ``join`` / ``skip`` overrides the scope rule (and a decline) in either
    direction.

    Workspace-scoped like its parent connection so the NUM-457 scope guard
    covers it; ``connection_id`` CASCADE-deletes with the connection because an
    override is meaningless without the calendar it overrides.
    """

    __tablename__ = "calendar_event_decisions"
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
    # Google Calendar event id. Opaque; unique per calendar, not globally.
    google_event_id: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    # "join" | "skip" — app.services.calendar_autojoin.EventDecision.
    decision: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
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
            name="uq_calendar_event_decision_connection_event",
        ),
    )
