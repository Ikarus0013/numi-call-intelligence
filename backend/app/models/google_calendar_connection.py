import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class GoogleCalendarConnection(Base):
    """NUM-1248: a per-user Google Calendar connection — the workspace-scoped row
    that stores the OAuth refresh token Numi uses to read *when* to auto-join a
    meeting (NUM-1245 parent).

    Mirrors :class:`app.models.bot_invite.BotInvite`'s scoping shape
    (``workspace_id`` + a user FK) but diverges on two points that matter:

    * The refresh token is **reversibly encrypted** (``refresh_token_ciphertext``,
      via :mod:`app.core.crypto`), NOT the one-way SHA-256 digest of
      :class:`app.models.meeting_api_token.MeetingApiToken`. We must replay this
      token to Google, so it has to round-trip.
    * ``user_id`` is NOT NULL with ``ondelete="CASCADE"`` (BotInvite uses SET
      NULL). This row *is* a user's credential — a connection with no owner is
      meaningless and must not outlive the user.

    ``provider`` defaults to ``"google"`` so a later Microsoft/Outlook adapter is
    a new provider value on the same table, not a schema rewrite (NUM-1245 §5 Q1).
    One live connection per (workspace, user, provider) — reconnect updates the
    row in place rather than duplicating (enforced by a unique constraint).
    """

    __tablename__ = "google_calendar_connections"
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
    # The user who owns this Google account connection. CASCADE (not SET NULL):
    # the encrypted refresh token is their personal credential, so it must be
    # removed with the user, never orphaned.
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Provider-agnostic by design (NUM-1245): "google" today, "microsoft" later.
    provider: Mapped[str] = mapped_column(
        sa.VARCHAR, nullable=False, server_default="google", default="google"
    )
    # Fernet ciphertext of the OAuth refresh token (app/core/crypto.py). Never
    # stored or logged in plaintext; decrypted only in-process at dispatch time.
    # Nullable (NUM-1340): a connection flipped to ``revoked`` nulls the dead
    # token — Google has rejected it, so there is no reason to retain the secret.
    refresh_token_ciphertext: Mapped[str | None] = mapped_column(
        sa.VARCHAR, nullable=True
    )
    # The scopes Google actually granted (space-delimited, verbatim from the
    # token response). Lets us detect a partial/downgraded grant before we rely
    # on calendar.events.readonly being present.
    scopes: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False, server_default="")
    # NUM-1249 incremental-sync cursor from events.list; null until first sync.
    sync_token: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    last_synced_at: Mapped[sa.DateTime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    # connected / revoked / error — the honest lifecycle state.
    status: Mapped[str] = mapped_column(
        sa.VARCHAR, nullable=False, server_default="connected", default="connected"
    )
    # --- NUM-1340 sync-failure backoff --------------------------------------
    # Consecutive non-terminal refresh failures (403 Calendar-API-disabled, 429,
    # 5xx, transport). Reset to 0 on any successful sync. When it crosses the
    # dispatcher's threshold the connection flips to ``status = "error"`` and
    # drops out of the poll set, so one tenant's misconfigured Workspace can no
    # longer burn the shared Google quota forever (invalid_grant stays a separate
    # terminal ``revoked`` path).
    consecutive_failure_count: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default="0", default=0
    )
    # While backing off, the poller skips this connection until now >= this time
    # (exponential per failure). Null when there is nothing to back off from.
    next_retry_at: Mapped[sa.DateTime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    # --- NUM-1250 auto-join rule config -------------------------------------
    # Master toggle. Server default FALSE: connecting a calendar never silently
    # arms auto-join. While off, app.services.calendar_autojoin.should_join
    # returns False for every event.
    auto_join_enabled: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.false(), default=False
    )
    # Which events to join once the toggle is on. VARCHAR of
    # app.services.calendar_autojoin.AutoJoinScope. Server default is
    # "only_owned" (DEFAULT_AUTO_JOIN_SCOPE) — deliberately NOT "all": the
    # "never silent all" requirement of NUM-1250.
    auto_join_scope: Mapped[str] = mapped_column(
        sa.VARCHAR,
        nullable=False,
        server_default="only_owned",
        default="only_owned",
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
            "user_id",
            "provider",
            name="uq_gcal_connection_workspace_user_provider",
        ),
    )
