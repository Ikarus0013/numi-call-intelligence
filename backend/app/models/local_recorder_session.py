import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class LocalRecorderSession(Base):
    """NUM-1251: a "someone is recording locally right now" signal for a workspace.

    NUM-1104's browser tab-recorder records in the page and only POSTs the result
    to ``/meetings/upload`` when it stops — so before this table there was no
    server-side way to know a recording was *in progress*. The auto-dispatch
    poller (NUM-1251) must back off when a human is already capturing a meeting
    locally (local recorder wins over an auto-joined bot, so the same room is
    never double-captured). While it records, the recorder heartbeats a row here;
    the poller treats a workspace with a live session — ``ended_at IS NULL`` and a
    recent ``heartbeat_at`` — as covered and does not auto-join.

    Workspace-scoped for the NUM-457 guard. ``client_session_id`` is the
    browser-minted id sent on every heartbeat so one recording maps to one row
    (upsert), and ``(workspace_id, client_session_id)`` is unique.
    """

    __tablename__ = "local_recorder_sessions"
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
    # SET NULL (not CASCADE): this is an ephemeral presence signal, not a personal
    # credential, so it may briefly outlive the user row without harm.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Browser-minted id, stable for one recording; the heartbeat upserts on it.
    client_session_id: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    started_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
    # Advanced on every heartbeat. A stale heartbeat means the tab went away
    # without a clean end, so the poller stops treating the session as live.
    heartbeat_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
    # Set when the recorder stops/cancels cleanly. NULL == still recording.
    ended_at: Mapped[sa.DateTime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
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
            "workspace_id",
            "client_session_id",
            name="uq_local_recorder_session_workspace_client",
        ),
    )
