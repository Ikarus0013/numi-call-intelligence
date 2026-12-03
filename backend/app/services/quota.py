"""Free-tier quota service (NUM-670 / NUM-405 §2-3).

Encapsulates the dormant-paywall gating rule. A workspace on
``plan='free'`` is gated when ``paywall_unlocked_at IS NULL`` AND either:

* ``calls_processed >= FREE_TIER_CALL_LIMIT`` (3), or
* ``first_call_at IS NOT NULL`` AND ``NOW() - first_call_at >= 7 days``.

Workspaces on ``plan='pilot'`` or with a non-null ``paywall_unlocked_at``
bypass the gate (Cal.com webhook sets both — see NUM-671).

Practice / read endpoints are intentionally NOT gated (NUM-405 §2): reps
must keep access to prior calls even after the cap is hit.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.workspace import Workspace
from app.services import analytics

GateReason = Literal["calls_exceeded", "trial_expired"]
QuotaStateLabel = Literal["allowed", "gated"]


def _trial_duration() -> timedelta:
    return timedelta(days=settings.free_tier_trial_days)


def _paywall_embed_url() -> str:
    """Append ``?embed=true`` to the configured Cal link.

    Frontend embeds via ``@calcom/embed-react`` and pulls the URL from
    the 402 response — keeping the embed query param server-side means
    the slug can be rotated without a frontend deploy.
    """
    base = settings.paywall_cal_link
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}embed=true"


@dataclass(frozen=True)
class QuotaState:
    """Resolved quota for one workspace.

    ``allowed`` is the only field enforcement needs; the rest is surfaced
    to the frontend via :func:`quota_block` for the gauge and headline.
    """

    allowed: bool
    reason: GateReason | None
    calls_remaining: int
    calls_processed: int
    calls_limit: int
    first_call_at: datetime | None
    trial_ends_at: datetime | None
    paywall_unlocked_at: datetime | None
    plan: str


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _trial_ends_at(first_call_at: datetime | None) -> datetime | None:
    first = _ensure_utc(first_call_at)
    if first is None:
        return None
    return first + _trial_duration()


def check_workspace_quota(
    workspace: Workspace,
    *,
    now: datetime | None = None,
) -> QuotaState:
    """Resolve a workspace's quota right now.

    ``now`` is an injection seam for tests; defaults to current UTC.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    now = _ensure_utc(now)

    limit = settings.free_tier_call_limit
    first_call_at = _ensure_utc(workspace.first_call_at)
    trial_ends = _trial_ends_at(first_call_at)
    processed = workspace.calls_processed
    plan = workspace.plan
    unlocked_at = _ensure_utc(workspace.paywall_unlocked_at)

    remaining = max(0, limit - processed)

    # Pilot plan or already-unlocked workspaces bypass the gate. The Cal
    # webhook (NUM-671) flips both flags atomically, but either one alone
    # is enough to unblock — kept loose so a manual SQL unlock works too.
    if plan == "pilot" or unlocked_at is not None:
        return QuotaState(
            allowed=True,
            reason=None,
            calls_remaining=remaining,
            calls_processed=processed,
            calls_limit=limit,
            first_call_at=first_call_at,
            trial_ends_at=trial_ends,
            paywall_unlocked_at=unlocked_at,
            plan=plan,
        )

    if processed >= limit:
        return QuotaState(
            allowed=False,
            reason="calls_exceeded",
            calls_remaining=0,
            calls_processed=processed,
            calls_limit=limit,
            first_call_at=first_call_at,
            trial_ends_at=trial_ends,
            paywall_unlocked_at=unlocked_at,
            plan=plan,
        )

    if first_call_at is not None and (now - first_call_at) >= _trial_duration():
        return QuotaState(
            allowed=False,
            reason="trial_expired",
            calls_remaining=remaining,
            calls_processed=processed,
            calls_limit=limit,
            first_call_at=first_call_at,
            trial_ends_at=trial_ends,
            paywall_unlocked_at=unlocked_at,
            plan=plan,
        )

    return QuotaState(
        allowed=True,
        reason=None,
        calls_remaining=remaining,
        calls_processed=processed,
        calls_limit=limit,
        first_call_at=first_call_at,
        trial_ends_at=trial_ends,
        paywall_unlocked_at=unlocked_at,
        plan=plan,
    )


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    dt = _ensure_utc(dt)
    # The plan example uses "Z" suffix instead of "+00:00".
    return dt.isoformat().replace("+00:00", "Z")


def quota_block(state: QuotaState) -> dict:
    """``quota`` payload — shared by GET /api/quota and the 402 body."""
    return {
        "calls_processed": state.calls_processed,
        "calls_limit": state.calls_limit,
        "first_call_at": _iso(state.first_call_at),
        "trial_ends_at": _iso(state.trial_ends_at),
    }


def quota_402_body(state: QuotaState) -> dict:
    """402 Payment Required body shape — NUM-405 §3 verbatim."""
    return {
        "error": "quota_exceeded",
        "reason": state.reason,
        "message": "Free trial limit reached. Book a pilot call to continue.",
        "quota": quota_block(state),
        "paywall": {
            "cal_link": settings.paywall_cal_link,
            "embed_url": _paywall_embed_url(),
        },
    }


def _state_label(state: QuotaState) -> QuotaStateLabel:
    return "allowed" if state.allowed else "gated"


def record_quota_state_transition(
    db: Session,
    workspace: Workspace,
    state: QuotaState,
    *,
    rep_id: uuid.UUID,
) -> bool:
    """Fire ``quota_checked`` only when the gating state flips.

    Compares ``state`` to ``workspaces.last_quota_state`` and, when they
    differ, updates the column and emits a single PostHog event.

    The transition memo lives on the row so a server restart doesn't lose
    it, and so all upload workers see the same prior state.

    Returns
    -------
    bool
        ``True`` if a transition was detected and the event was emitted,
        ``False`` if the state hasn't changed (no event).
    """
    new_label: QuotaStateLabel = _state_label(state)
    prior = workspace.last_quota_state
    if prior == new_label:
        return False

    # Stamp the new label first so a concurrent caller doesn't re-fire on
    # the same transition. The UPDATE is conditional on the prior value to
    # keep two workers racing on the same flip from double-firing.
    # The caller owns the commit — pairing this with their other writes
    # keeps the request's transaction boundary intact.
    result = db.execute(
        sa.text(
            """
            UPDATE workspaces
               SET last_quota_state = :new_label
             WHERE id = :ws_id
               AND (last_quota_state IS DISTINCT FROM :new_label)
            """
        ),
        {"ws_id": workspace.id, "new_label": new_label},
    )
    if result.rowcount != 1:
        return False
    workspace.last_quota_state = new_label

    analytics.capture(
        "quota_checked",
        workspace_id=str(workspace.id),
        rep_id=str(rep_id),
        plan=workspace.plan,
        consent_attested=workspace.consent_attested,
        calls_processed=state.calls_processed,
        calls_remaining=state.calls_remaining,
        trial_ends_at=_iso(state.trial_ends_at),
        state=new_label,
    )
    return True


def record_processed_call(
    db: Session,
    workspace_id: uuid.UUID,
    call_id: uuid.UUID,
) -> bool:
    """Stamp ``calls.processed_at`` and bump the workspace counter.

    Idempotent: only the first transition increments. Subsequent calls
    with the same ``call_id`` find ``processed_at`` already set and
    return ``False`` without touching ``workspaces``.

    Returns
    -------
    bool
        ``True`` if the counter was incremented, ``False`` if the call
        was already processed (no-op).
    """
    result = db.execute(
        sa.text(
            """
            UPDATE calls
               SET processed_at = NOW()
             WHERE id = :call_id
               AND processed_at IS NULL
            """
        ),
        {"call_id": call_id},
    )
    if result.rowcount != 1:
        return False

    db.execute(
        sa.text(
            """
            UPDATE workspaces
               SET calls_processed = calls_processed + 1,
                   first_call_at = COALESCE(first_call_at, NOW())
             WHERE id = :ws_id
            """
        ),
        {"ws_id": workspace_id},
    )
    return True
