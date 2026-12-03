"""app/services/meeting_quota.py — NUM-1400 open-signup cost guardrail.

Per-workspace cap on NEW recorded meetings per calendar month (UTC),
configured via MEETING_MONTHLY_QUOTA (0 = disabled). This is an abuse
guardrail, not billing: open signup means strangers can consume Whisper
minutes and LLM tokens, and without a cap one viral comment becomes a cost
incident and a full transcription queue during the launch window.

Enforced at the two entry points that start paid processing, each against
its own counter:

* ``check_dispatch_quota`` — POST /meetings/invite counts this month's
  BotInvite rows. Dispatches are counted (not the meetings they later
  produce) so a burst of invites cannot outrun the meeting rows that only
  appear when the capture uploads minutes later.
* ``check_upload_quota`` — POST /meetings/upload (human sessions only)
  counts this month's non-sample Meeting rows.

A bot-capture forward (role=bot_uploader) is exempt: its dispatch was
already gated, and refusing an already-recorded capture would only drop
audio. Because bot meetings land in the Meeting count too, the two counters
jointly bound a workspace at under 2x the cap in the worst case — fine for
a guardrail whose job is bounding cost, not exact metering.

Both routes surface the same 429 via the app-level MeetingQuotaExceeded
handler in main.py; the frontend upload modal and InviteNumi panel render
the ``detail`` message as their real error state.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.bot_invite import BotInvite
from app.models.meeting import Meeting


class MeetingQuotaExceeded(Exception):
    """Raised when a workspace is at its monthly recorded-meeting cap."""

    def __init__(self, used: int, limit: int) -> None:
        super().__init__(f"meeting quota exceeded ({used}/{limit} this month)")
        self.used = used
        self.limit = limit


def _month_start(now: datetime | None, *, aware: bool) -> datetime:
    """First instant of the current UTC month.

    ``meetings.created_at`` is a NAIVE UTC timestamp while
    ``bot_invites.created_at`` is tz-aware, so each counter needs the
    matching flavour or the comparison silently misbuckets.
    """
    now = now or datetime.now(timezone.utc)
    tz = timezone.utc if aware else None
    return datetime(now.year, now.month, 1, tzinfo=tz)


def check_upload_quota(
    db: Session, workspace_id: uuid.UUID, now: datetime | None = None
) -> None:
    """Raise :exc:`MeetingQuotaExceeded` when the workspace's non-sample
    Meeting rows this month have reached the cap. No-op when disabled."""
    limit = settings.meeting_monthly_quota
    if limit <= 0:
        return
    used = (
        db.query(func.count(Meeting.id))
        .filter(
            Meeting.workspace_id == workspace_id,
            Meeting.is_sample.is_(False),
            Meeting.created_at >= _month_start(now, aware=False),
        )
        .scalar()
        or 0
    )
    if used >= limit:
        _emit_blocked(workspace_id, source="upload", used=used, limit=limit)
        raise MeetingQuotaExceeded(used, limit)


def check_dispatch_quota(
    db: Session, workspace_id: uuid.UUID, now: datetime | None = None
) -> None:
    """Raise :exc:`MeetingQuotaExceeded` when the workspace's bot dispatches
    this month have reached the cap. No-op when disabled."""
    limit = settings.meeting_monthly_quota
    if limit <= 0:
        return
    used = (
        db.query(func.count(BotInvite.id))
        .filter(
            BotInvite.workspace_id == workspace_id,
            BotInvite.created_at >= _month_start(now, aware=True),
        )
        .scalar()
        or 0
    )
    if used >= limit:
        _emit_blocked(workspace_id, source="dispatch", used=used, limit=limit)
        raise MeetingQuotaExceeded(used, limit)


def _emit_blocked(
    workspace_id: uuid.UUID, *, source: str, used: int, limit: int
) -> None:
    """NUM-1444: surface a tripped quota on the Launch abuse dashboard.

    Best-effort and import-local so the guardrail service carries no hard
    dependency on analytics and never fails a request if capture raises.
    """
    try:
        from app.services import analytics

        analytics.capture_guardrail(
            "meeting_quota_blocked",
            workspace_id=str(workspace_id),
            distinct_id=str(workspace_id),
            source=source,
            used=used,
            limit=limit,
        )
    except Exception:  # pragma: no cover - observability must never break the gate
        pass
