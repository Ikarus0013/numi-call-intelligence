"""Lifecycle activation events for the PLG loop (NUM-1740).

Three signup-to-value signals the lifecycle email triggers and the PostHog
funnel (project 189591, dashboard 904522) key off:

* ``calendar_connected`` — a Google Calendar connection was established
  (fires on every successful connect; ``reconnect`` distinguishes repeats).
  No idempotency stamp needed: ``google_calendar_connections.created_at``
  already records first-connect per user, and funnels count first occurrence
  per distinct_id.
* ``first_meeting_recorded`` — the workspace's first recording landed in the
  pipeline (mirrored by ``workspaces.first_meeting_recorded_at``).
* ``first_meeting_summarized`` — the workspace's first meeting reached
  ``done`` with a summary (mirrored by ``workspaces.first_meeting_summarized_at``).

The ``first_*`` pair follows the :mod:`app.services.activation` pattern:
an atomic ``UPDATE … WHERE <col> IS NULL`` CAS so concurrent pipeline
workers / re-runs can only stamp (and fire) once, and the event cannot fire
without the stamp. Dispatch goes through :mod:`app.services.analytics` so
events are workspace-grouped and the consent gate strips PII when the
workspace has not attested.

Every entry point is best-effort: analytics failures log and return, they
never break the auth flow or the meeting pipeline.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.workspace import Workspace
from app.services import analytics

logger = logging.getLogger(__name__)


def _seconds_since(ts: datetime | None, now: datetime | None) -> int | None:
    if ts is None or now is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return int((now - ts).total_seconds())


def record_calendar_connected(
    db: Session,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    reconnect: bool,
) -> None:
    """Emit ``calendar_connected`` after a successful OAuth callback.

    Fires on every successful connect — the lifecycle trigger "signed up but
    no calendar connected in 24h" reads ``google_calendar_connections``
    directly, so no stamp column is needed here. ``reconnect`` is True when
    the callback updated an existing connection row.
    """
    try:
        ws = db.get(Workspace, workspace_id)
        analytics.capture(
            "calendar_connected",
            workspace_id=str(workspace_id),
            rep_id=str(user_id),
            plan=getattr(ws, "plan", None),
            consent_attested=bool(getattr(ws, "consent_attested", False)),
            reconnect=reconnect,
            seconds_since_signup=_seconds_since(
                getattr(ws, "created_at", None), datetime.now(timezone.utc)
            ),
        )
    except Exception:
        logger.exception(
            "Failed to emit 'calendar_connected' for workspace %s", workspace_id
        )


def record_first_meeting_recorded(
    db: Session,
    workspace_id: uuid.UUID,
    rep_id: uuid.UUID | None,
) -> bool:
    """Stamp ``workspaces.first_meeting_recorded_at`` + fire the event once.

    Called at pipeline intake for every meeting; only the workspace's first
    one flips the column and emits. Returns ``True`` iff this call performed
    the transition.
    """
    return _stamp_and_fire(
        db,
        workspace_id,
        rep_id,
        column="first_meeting_recorded_at",
        event="first_meeting_recorded",
    )


def record_first_meeting_summarized(
    db: Session,
    workspace_id: uuid.UUID,
    rep_id: uuid.UUID | None,
) -> bool:
    """Stamp ``workspaces.first_meeting_summarized_at`` + fire the event once.

    Called after the meeting's ``done`` commit; only the workspace's first
    summarized meeting flips the column and emits. Returns ``True`` iff this
    call performed the transition.
    """
    return _stamp_and_fire(
        db,
        workspace_id,
        rep_id,
        column="first_meeting_summarized_at",
        event="first_meeting_summarized",
    )


_ALLOWED_COLUMNS = {"first_meeting_recorded_at", "first_meeting_summarized_at"}


def _stamp_and_fire(
    db: Session,
    workspace_id: uuid.UUID,
    rep_id: uuid.UUID | None,
    *,
    column: str,
    event: str,
) -> bool:
    if column not in _ALLOWED_COLUMNS:  # pragma: no cover - programmer error
        raise ValueError(f"unexpected lifecycle column {column!r}")

    try:
        result = db.execute(
            sa.text(
                f"""
                UPDATE workspaces
                   SET {column} = NOW()
                 WHERE id = :ws_id
                   AND {column} IS NULL
                RETURNING {column}, created_at, plan, consent_attested
                """
            ),
            {"ws_id": workspace_id},
        )
        row = result.first()
        if row is None:
            return False
        db.commit()
    except Exception:
        logger.exception(
            "Failed to stamp %s for workspace %s", column, workspace_id
        )
        return False

    stamped_at, created_at, plan, consent_attested = row

    try:
        analytics.capture(
            event,
            workspace_id=str(workspace_id),
            # Bot/service-initiated meetings may carry no uploader; fall back
            # to the workspace id so the event still lands in the group.
            rep_id=str(rep_id or workspace_id),
            plan=plan,
            consent_attested=bool(consent_attested),
            seconds_since_signup=_seconds_since(created_at, stamped_at),
        )
    except Exception:
        logger.exception(
            "Failed to emit %r for workspace %s", event, workspace_id
        )

    return True
