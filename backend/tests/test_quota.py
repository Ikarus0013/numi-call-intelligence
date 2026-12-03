"""Unit tests for the free-tier quota service (NUM-670 / NUM-405 §2-3).

Covers the four `Done when` unit cases from the issue:

* gated by calls (`calls_processed >= limit`)
* gated by time (`now - first_call_at >= trial`)
* unlocked by paywall (``paywall_unlocked_at IS NOT NULL`` bypasses)
* pilot plan bypasses (`plan='pilot'` bypasses regardless of counters)

Plus the response-shape helpers (`quota_block`, `quota_402_body`) and
the idempotent counter increment helper (`record_processed_call`).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.call import Call
from app.models.workspace import Workspace
from app.services.quota import (
    check_workspace_quota,
    quota_402_body,
    quota_block,
    record_processed_call,
)


# ---------------------------------------------------------------------------
# in-memory Workspace stand-ins (no DB needed for the pure gating tests)
# ---------------------------------------------------------------------------


def _ws(
    *,
    plan: str = "free",
    calls_processed: int = 0,
    first_call_at: datetime | None = None,
    paywall_unlocked_at: datetime | None = None,
) -> Workspace:
    """Build a minimal Workspace instance for pure-function tests.

    Not flushed to the DB — only the columns the quota service reads
    matter. Using the ORM constructor keeps the field names honest.
    """
    return Workspace(
        id=uuid.uuid4(),
        name="Quota test ws",
        plan=plan,
        calls_processed=calls_processed,
        first_call_at=first_call_at,
        paywall_unlocked_at=paywall_unlocked_at,
    )


# ---------------------------------------------------------------------------
# Gating rule — the four headline cases
# ---------------------------------------------------------------------------


def test_fresh_workspace_is_allowed():
    state = check_workspace_quota(_ws())
    assert state.allowed is True
    assert state.reason is None
    assert state.calls_remaining == settings.free_tier_call_limit
    assert state.first_call_at is None
    assert state.trial_ends_at is None


def test_gated_by_calls_when_processed_reaches_limit():
    ws = _ws(
        calls_processed=settings.free_tier_call_limit,
        first_call_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    state = check_workspace_quota(ws)
    assert state.allowed is False
    assert state.reason == "calls_exceeded"
    assert state.calls_remaining == 0
    assert state.calls_processed == settings.free_tier_call_limit


def test_calls_limit_strict_inequality_at_one_below():
    """One below the cap is still allowed — gating fires at == not >."""
    ws = _ws(
        calls_processed=settings.free_tier_call_limit - 1,
        first_call_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    state = check_workspace_quota(ws)
    assert state.allowed is True
    assert state.calls_remaining == 1


def test_gated_by_time_after_trial_expires():
    """7 days after first_call_at the trial expires even under the call cap."""
    eight_days_ago = datetime.now(timezone.utc) - timedelta(days=8)
    ws = _ws(calls_processed=1, first_call_at=eight_days_ago)
    state = check_workspace_quota(ws)
    assert state.allowed is False
    assert state.reason == "trial_expired"
    # Remaining calls is still surfaced for the gauge even when trial-expired.
    assert state.calls_remaining == settings.free_tier_call_limit - 1


def test_not_gated_by_time_just_inside_trial():
    six_days_ago = datetime.now(timezone.utc) - timedelta(days=6)
    ws = _ws(calls_processed=1, first_call_at=six_days_ago)
    state = check_workspace_quota(ws)
    assert state.allowed is True
    assert state.reason is None


def test_unlocked_by_paywall_bypasses_call_cap():
    """paywall_unlocked_at IS NOT NULL bypasses even at the cap."""
    ws = _ws(
        calls_processed=settings.free_tier_call_limit + 10,
        first_call_at=datetime.now(timezone.utc) - timedelta(days=30),
        paywall_unlocked_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    state = check_workspace_quota(ws)
    assert state.allowed is True
    assert state.reason is None
    # Counter still reflects reality even when unlocked.
    assert state.calls_processed == settings.free_tier_call_limit + 10


def test_pilot_plan_bypasses_gate():
    ws = _ws(
        plan="pilot",
        calls_processed=settings.free_tier_call_limit + 99,
        first_call_at=datetime.now(timezone.utc) - timedelta(days=365),
    )
    state = check_workspace_quota(ws)
    assert state.allowed is True
    assert state.plan == "pilot"


def test_calls_exceeded_takes_precedence_over_trial_expired():
    """When both gates fire, calls_exceeded is reported (deterministic UX)."""
    ws = _ws(
        calls_processed=settings.free_tier_call_limit,
        first_call_at=datetime.now(timezone.utc) - timedelta(days=30),
    )
    state = check_workspace_quota(ws)
    assert state.allowed is False
    assert state.reason == "calls_exceeded"


def test_naive_first_call_at_is_treated_as_utc():
    """PostgreSQL can return naive datetimes through the ORM in some configs;
    the gating must not blow up on them."""
    naive = datetime.utcnow() - timedelta(days=8)  # tz-naive on purpose
    ws = _ws(calls_processed=1, first_call_at=naive)
    state = check_workspace_quota(ws)
    assert state.allowed is False
    assert state.reason == "trial_expired"


# ---------------------------------------------------------------------------
# Response shape helpers — keep the wire format honest
# ---------------------------------------------------------------------------


def test_quota_block_shape_for_fresh_workspace():
    block = quota_block(check_workspace_quota(_ws()))
    assert block == {
        "calls_processed": 0,
        "calls_limit": settings.free_tier_call_limit,
        "first_call_at": None,
        "trial_ends_at": None,
    }


def test_quota_block_iso_timestamps_for_started_workspace():
    started = datetime(2026, 5, 17, 9, 14, 0, tzinfo=timezone.utc)
    block = quota_block(
        check_workspace_quota(_ws(calls_processed=1, first_call_at=started))
    )
    assert block["first_call_at"] == "2026-05-17T09:14:00Z"
    assert block["trial_ends_at"] == "2026-05-24T09:14:00Z"


def test_quota_402_body_has_all_required_fields():
    ws = _ws(
        calls_processed=settings.free_tier_call_limit,
        first_call_at=datetime(2026, 5, 17, 9, 14, 0, tzinfo=timezone.utc),
    )
    body = quota_402_body(check_workspace_quota(ws))
    assert body["error"] == "quota_exceeded"
    assert body["reason"] == "calls_exceeded"
    assert body["message"]
    assert body["quota"]["calls_processed"] == settings.free_tier_call_limit
    assert body["quota"]["calls_limit"] == settings.free_tier_call_limit
    assert body["paywall"]["cal_link"] == settings.paywall_cal_link
    assert body["paywall"]["embed_url"].endswith("embed=true")


# ---------------------------------------------------------------------------
# Counter increment — integration tests against a real DB
# ---------------------------------------------------------------------------


def _make_db_workspace(db: Session) -> Workspace:
    workspace = Workspace(
        id=uuid.uuid4(),
        name="Counter test ws",
        slug=f"quota-{uuid.uuid4().hex[:8]}",
    )
    db.add(workspace)
    db.flush()
    return workspace


def _make_db_call(db: Session, workspace_id: uuid.UUID, status: str = "analyzing") -> Call:
    call = Call(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        source="manual_upload",
        status=status,
    )
    db.add(call)
    db.flush()
    return call


def test_record_processed_call_increments_once(db_session: Session):
    ws = _make_db_workspace(db_session)
    call = _make_db_call(db_session, ws.id)

    assert record_processed_call(db_session, ws.id, call.id) is True

    db_session.expire(ws)
    refreshed = db_session.get(Workspace, ws.id)
    assert refreshed.calls_processed == 1
    assert refreshed.first_call_at is not None


def test_record_processed_call_is_idempotent(db_session: Session):
    """Second call with the same call_id is a no-op — counter stays at 1."""
    ws = _make_db_workspace(db_session)
    call = _make_db_call(db_session, ws.id)

    assert record_processed_call(db_session, ws.id, call.id) is True
    assert record_processed_call(db_session, ws.id, call.id) is False

    db_session.expire(ws)
    refreshed = db_session.get(Workspace, ws.id)
    assert refreshed.calls_processed == 1


def test_record_processed_call_preserves_existing_first_call_at(db_session: Session):
    """If first_call_at was set (e.g. backfill), COALESCE keeps it stable."""
    ws = _make_db_workspace(db_session)
    preset = datetime(2026, 4, 1, 8, 0, 0, tzinfo=timezone.utc)
    db_session.execute(
        sa.text("UPDATE workspaces SET first_call_at = :ts WHERE id = :id"),
        {"ts": preset, "id": ws.id},
    )
    db_session.flush()
    call = _make_db_call(db_session, ws.id)

    assert record_processed_call(db_session, ws.id, call.id) is True

    db_session.expire(ws)
    refreshed = db_session.get(Workspace, ws.id)
    assert refreshed.calls_processed == 1
    # first_call_at is TIMESTAMPTZ: the driver returns it tz-aware in the
    # *session's* timezone (e.g. 10:00+02:00 on a CEST machine for 08:00Z).
    # Compare instants; never .replace() tzinfo on an aware value — that
    # rewrites the instant. Naive fallback keeps the app's naive==UTC
    # convention for exotic driver configs.
    got = refreshed.first_call_at
    assert got is not None
    if got.tzinfo is None:
        got = got.replace(tzinfo=timezone.utc)
    assert got == preset


def test_record_processed_call_counts_distinct_calls_independently(db_session: Session):
    ws = _make_db_workspace(db_session)
    call_a = _make_db_call(db_session, ws.id)
    call_b = _make_db_call(db_session, ws.id)

    assert record_processed_call(db_session, ws.id, call_a.id) is True
    assert record_processed_call(db_session, ws.id, call_b.id) is True

    db_session.expire(ws)
    refreshed = db_session.get(Workspace, ws.id)
    assert refreshed.calls_processed == 2
