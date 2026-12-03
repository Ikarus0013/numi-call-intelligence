import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class BotInvite(Base):
    """NUM-1121: one "invite Numi" request — the workspace-scoped record that ties
    a user's paste-a-Teams-link action to an orchestrator session (NUM-1119).

    The NUM-1119 orchestrator (``deploy/vexa-bot/orchestrator``) holds the live
    session state in memory and its ``GET /sessions`` is global (not
    workspace-aware). This row is how the backend knows *which workspace* a given
    orchestrator session belongs to, so one workspace can never poll another's
    bot. It caches the last-seen honest state so the list view is cheap and a
    finished invite still reads correctly after the orchestrator forgets it.
    """

    __tablename__ = "bot_invites"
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
    # Who invited the bot. SET NULL if they leave the workspace.
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    # The orchestrator's session id (its in-memory key). We poll it for status.
    # Nullable because the auto-dispatch poller (NUM-1251/NUM-1255) RESERVES this
    # row before it spawns — the dedup row must exist and be committed before the
    # orchestrator hands back a session id, so a failed post-spawn commit can't
    # lose it and let the next tick double-dispatch. A human "invite Numi" paste
    # and every finished dispatch always set it; the status poller skips a
    # still-NULL reservation instead of polling a session that doesn't exist yet.
    session_id: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True, index=True)
    # NUM-1176: the platform-native meeting id the orchestrator resolved for the
    # spawn (Teams: the full join URL; Meet: the xxx-yyyy-zzz code). This is the
    # key the Vexa capture stack itself uses for the meeting, so it is the ONE
    # identifier the pull adapter can echo back at upload time. It binds a
    # finished capture to THIS invite's workspace — without it, every capture
    # landed in whichever workspace the static upload token happened to belong
    # to (the Acme misdelivery this ticket fixes).
    native_meeting_id: Mapped[str | None] = mapped_column(
        sa.VARCHAR, nullable=True, index=True
    )
    # NUM-1335: the per-invite SECRET the capture->workspace binding keys on.
    # native_meeting_id above is NOT secret (a Meet code is the room code every
    # participant sees), so binding on it let any workspace that knew a victim's
    # code steal the capture. This nonce is minted at invite time, carried
    # through the orchestrator + bot to the pull adapter, and echoed back at
    # upload time; the resolver maps a capture to THIS invite's workspace by the
    # nonce and refuses on no-match. Nullable + UNIQUE (partial, NULL-free):
    # pre-nonce invites simply cannot be bound and their captures fail closed.
    capture_nonce: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # NUM-1251: the Google Calendar event id this invite was auto-dispatched for.
    # NULL for a human "invite Numi" paste (no calendar event behind it); set only
    # by the auto-dispatch poller. It is the dedup key — the poller refuses to
    # spawn a second bot for an event that already has an invite row, so one poll
    # tick (or the next) can never double-dispatch the same meeting.
    google_event_id: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    meeting_url: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    platform: Mapped[str] = mapped_column(
        sa.VARCHAR, nullable=False, server_default="teams", default="teams"
    )
    title: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # Cached honest state from the orchestrator: joining / in_lobby / admitted /
    # capturing / processing / done / failed / unknown. Never invented — it is
    # whatever the last successful poll returned.
    last_state: Mapped[str] = mapped_column(
        sa.VARCHAR, nullable=False, server_default="joining", default="joining"
    )
    # Exactly what Vexa said (so an "unknown" honest state is still inspectable).
    last_raw_status: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # Populated on a failed session — the honest reason (lobby timeout, denied…).
    error_reason: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # Consent signals surfaced from the orchestrator (NUM-1067): did the
    # in-meeting announcement post, and by which method ("chat" | "name_only").
    announce_posted: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.false(), default=False
    )
    announce_method: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # NUM-1601: the meeting row this invite's capture actually landed in. Set at
    # upload time, where the capture_nonce already resolves the exact invite
    # (meetings._resolve_capture_invite), so this is an exact link and never a
    # heuristic match on workspace + timestamp. Without it the invite had no way
    # to know its own outcome: `processing` is a handoff state and the card sat
    # in it forever even though the transcript existed. NULL until a capture
    # lands (and permanently NULL for an invite whose bot never captured).
    meeting_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("meetings.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # NUM-1601: when this invite first entered `processing`. Bounds the handoff
    # window so the card can never spin indefinitely. `updated_at` cannot serve:
    # the 4s poll rewrites it every tick, so a stalled invite looks perpetually
    # fresh (live: row 554362ce sat in `processing` with no way out).
    processing_at: Mapped[sa.DateTime | None] = mapped_column(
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
