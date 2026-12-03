"""Workspace activation detection (NUM-693 / NUM-423 §2).

A workspace is "activated" the moment both signals have happened:

* ``call_processed`` — coaching pipeline ran to completion at least once
  (mirrored by ``workspaces.first_call_at IS NOT NULL``).
* ``coaching_result_viewed`` — a rep opened the call detail page and saw
  coaching output (mirrored by ``workspaces.first_coaching_viewed_at IS
  NOT NULL``).

``check_and_fire_activated`` atomically stamps ``activated_at`` once both
flags are set, then emits the ``activated`` PostHog event with the
``seconds_since_signup`` and ``calls_uploaded_count`` properties spec'd
in NUM-423. The UPDATE … WHERE activated_at IS NULL guard makes the
call idempotent across concurrent processors and pipeline retries.

PostHog dispatch goes through :mod:`app.services.analytics` so the
event is workspace-grouped and the consent gate strips PII when the
workspace has not yet attested.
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


def _seconds_since(ts: datetime | None, now: datetime) -> int | None:
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return int((now - ts).total_seconds())


def stamp_first_session(
    db: Session,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    plan: str | None,
    consent_attested: bool,
) -> bool:
    """Stamp ``users.first_session_at`` + emit ``app_first_opened`` on first hit.

    Atomic CAS on the first-session gate so concurrent session-mint paths
    (login + Google callback + onboarding completion racing on the same
    user_id) can only flip the column once. The event is fired in the
    same call so it is impossible to set the column without an event.

    The handler is best-effort: PostHog failures log but never raise, so
    the auth flow stays unaffected.

    Returns
    -------
    bool
        ``True`` if this call stamped the column (and fired the event),
        ``False`` if another path already did.
    """
    result = db.execute(
        sa.text(
            """
            UPDATE users
               SET first_session_at = NOW()
             WHERE id = :user_id
               AND first_session_at IS NULL
            RETURNING first_session_at, created_at
            """
        ),
        {"user_id": user_id},
    )
    row = result.first()
    if row is None:
        return False

    first_session_at, created_at = row
    seconds_since_signup = _seconds_since(created_at, first_session_at)

    try:
        analytics.capture(
            "app_first_opened",
            workspace_id=str(workspace_id),
            rep_id=str(user_id),
            plan=plan,
            consent_attested=consent_attested,
            seconds_since_signup=seconds_since_signup,
        )
    except Exception:
        logger.exception(
            "Failed to emit 'app_first_opened' for user %s", user_id
        )

    return True


def record_coaching_viewed(
    db: Session,
    workspace_id: uuid.UUID,
) -> bool:
    """Stamp ``workspaces.first_coaching_viewed_at`` on first view.

    Idempotent — only the first viewing flips the column. Subsequent
    calls find it already set and no-op without bumping the timestamp.

    Returns
    -------
    bool
        ``True`` if this call performed the transition, ``False`` if the
        column was already set.
    """
    result = db.execute(
        sa.text(
            """
            UPDATE workspaces
               SET first_coaching_viewed_at = NOW()
             WHERE id = :ws_id
               AND first_coaching_viewed_at IS NULL
            """
        ),
        {"ws_id": workspace_id},
    )
    return result.rowcount == 1


def check_and_fire_activated(
    db: Session,
    workspace_id: uuid.UUID,
    rep_id: uuid.UUID,
) -> bool:
    """Stamp ``activated_at`` + emit ``activated`` event if both signals fired.

    Re-reads the workspace, evaluates the gate, and atomically transitions
    ``activated_at`` from NULL to NOW() under
    ``WHERE activated_at IS NULL`` so concurrent callers can't double-fire.

    Returns
    -------
    bool
        ``True`` if this call performed the transition (and fired the
        PostHog event), ``False`` otherwise.
    """
    ws = db.get(Workspace, workspace_id)
    if ws is None:
        return False
    if ws.activated_at is not None:
        return False
    if ws.first_call_at is None or ws.first_coaching_viewed_at is None:
        return False

    result = db.execute(
        sa.text(
            """
            UPDATE workspaces
               SET activated_at = NOW()
             WHERE id = :ws_id
               AND activated_at IS NULL
            RETURNING activated_at, created_at, calls_processed, plan, consent_attested
            """
        ),
        {"ws_id": workspace_id},
    )
    row = result.first()
    if row is None:
        # Another worker beat us to the transition; no event.
        return False

    activated_at, created_at, calls_processed, plan, consent_attested = row
    seconds_since_signup = _seconds_since(created_at, activated_at)

    try:
        analytics.capture(
            "activated",
            workspace_id=str(workspace_id),
            rep_id=str(rep_id),
            plan=plan,
            consent_attested=bool(consent_attested),
            seconds_since_signup=seconds_since_signup,
            calls_uploaded_count=calls_processed,
        )
    except Exception:
        logger.exception(
            "Failed to emit 'activated' event for workspace %s", workspace_id
        )

    return True
