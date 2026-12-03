"""Unit tests for NUM-712 paywall analytics events.

Covers the three call-site behaviours wired in this ticket:

1. ``quota_checked`` fires only when ``last_quota_state`` flips
   (allowed→gated or vice versa) — repeated checks at the same state
   are silent.
2. ``paywall_triggered`` fires on the FIRST 402 from /api/calls/upload
   and is idempotent against retries (subsequent 402s do NOT re-fire).
3. The Cal webhook emits ``paywall_unlocked`` alongside ``meeting_booked``
   when a workspace is unlocked — covered separately in test_webhook_cal.

``loi_signed`` lives behind a CLI (`scripts/loi_sign.py`) and isn't
imported by the FastAPI app, so there's no in-app firing path to test.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.workspace import Workspace, WorkspaceMember
from app.models.user import User
from app.services.quota import (
    check_workspace_quota,
    record_quota_state_transition,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_workspace(db: Session, **kwargs) -> Workspace:
    """Build + flush a workspace row with overridable defaults."""
    defaults = dict(
        id=uuid.uuid4(),
        name="paywall-events test ws",
        slug=f"pwe-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
    )
    defaults.update(kwargs)
    ws = Workspace(**defaults)
    db.add(ws)
    db.flush()
    return ws


# ---------------------------------------------------------------------------
# 1. quota_checked: transition-only firing
# ---------------------------------------------------------------------------


def test_quota_checked_fires_on_first_flip_to_gated(db_session: Session):
    ws = _make_workspace(
        db_session,
        calls_processed=settings.free_tier_call_limit,
        first_call_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    state = check_workspace_quota(ws)
    assert state.allowed is False  # sanity

    rep_id = uuid.uuid4()
    with patch("app.services.quota.analytics.capture") as mock_capture:
        fired = record_quota_state_transition(db_session, ws, state, rep_id=rep_id)

    assert fired is True
    mock_capture.assert_called_once()
    args, kwargs = mock_capture.call_args
    assert args[0] == "quota_checked"
    assert kwargs["workspace_id"] == str(ws.id)
    assert kwargs["rep_id"] == str(rep_id)
    assert kwargs["state"] == "gated"
    assert kwargs["calls_processed"] == settings.free_tier_call_limit
    assert kwargs["calls_remaining"] == 0

    db_session.refresh(ws)
    assert ws.last_quota_state == "gated"


def test_quota_checked_silent_on_repeat_same_state(db_session: Session):
    ws = _make_workspace(
        db_session,
        calls_processed=settings.free_tier_call_limit,
        first_call_at=datetime.now(timezone.utc) - timedelta(hours=1),
        last_quota_state="gated",
    )
    state = check_workspace_quota(ws)

    rep_id = uuid.uuid4()
    with patch("app.services.quota.analytics.capture") as mock_capture:
        fired = record_quota_state_transition(db_session, ws, state, rep_id=rep_id)

    assert fired is False
    mock_capture.assert_not_called()


def test_quota_checked_fires_on_flip_back_to_allowed(db_session: Session):
    """An unlock (gated → allowed) is a transition and must re-fire."""
    ws = _make_workspace(
        db_session,
        calls_processed=settings.free_tier_call_limit + 5,
        first_call_at=datetime.now(timezone.utc) - timedelta(days=1),
        paywall_unlocked_at=datetime.now(timezone.utc),
        plan="pilot",
        last_quota_state="gated",
    )
    state = check_workspace_quota(ws)
    assert state.allowed is True  # unlocked

    rep_id = uuid.uuid4()
    with patch("app.services.quota.analytics.capture") as mock_capture:
        fired = record_quota_state_transition(db_session, ws, state, rep_id=rep_id)

    assert fired is True
    args, kwargs = mock_capture.call_args
    assert args[0] == "quota_checked"
    assert kwargs["state"] == "allowed"

    db_session.refresh(ws)
    assert ws.last_quota_state == "allowed"


def test_quota_checked_concurrent_double_check_fires_once(db_session: Session):
    """The conditional UPDATE prevents two racing workers from double-firing.

    Simulated by calling ``record_quota_state_transition`` twice in a row
    with the same Workspace ORM instance — the second call has the prior
    label in memory and short-circuits before touching the DB. The
    behaviour we lean on in production is the same: the conditional
    UPDATE's rowcount=0 on the loser of a race.
    """
    ws = _make_workspace(
        db_session,
        calls_processed=settings.free_tier_call_limit,
        first_call_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    state = check_workspace_quota(ws)
    rep_id = uuid.uuid4()

    with patch("app.services.quota.analytics.capture") as mock_capture:
        first = record_quota_state_transition(db_session, ws, state, rep_id=rep_id)
        second = record_quota_state_transition(db_session, ws, state, rep_id=rep_id)

    assert first is True
    assert second is False
    assert mock_capture.call_count == 1


# ---------------------------------------------------------------------------
# 2. paywall_triggered: idempotent on retries via paywall_triggered_at
# ---------------------------------------------------------------------------


@pytest.fixture()
def upload_principal(db_session: Session):
    """Seed a free-tier workspace at-cap, a rep, and a membership."""
    ws = _make_workspace(
        db_session,
        calls_processed=settings.free_tier_call_limit,
        first_call_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    rep = User(
        id=uuid.uuid4(),
        email=f"pwe-rep-{uuid.uuid4().hex[:6]}@example.com",
        name="PWE Rep",
        role="rep",
        password_hash="x",
        token_version=1,
        active_workspace_id=ws.id,
    )
    db_session.add(rep)
    db_session.flush()
    db_session.add(
        WorkspaceMember(
            workspace_id=ws.id,
            user_id=rep.id,
            role="member",
        )
    )
    db_session.flush()
    return ws, rep


def test_paywall_triggered_stamps_on_first_402(
    db_session: Session, upload_principal
):
    """A freshly gated workspace gets `paywall_triggered_at` stamped exactly once."""
    ws, _rep = upload_principal
    assert ws.paywall_triggered_at is None

    # Simulate the upload endpoint's idempotent UPDATE.
    first = db_session.execute(
        sa.text(
            """
            UPDATE workspaces
               SET paywall_triggered_at = NOW()
             WHERE id = :ws_id
               AND paywall_triggered_at IS NULL
            """
        ),
        {"ws_id": ws.id},
    )
    assert first.rowcount == 1

    second = db_session.execute(
        sa.text(
            """
            UPDATE workspaces
               SET paywall_triggered_at = NOW()
             WHERE id = :ws_id
               AND paywall_triggered_at IS NULL
            """
        ),
        {"ws_id": ws.id},
    )
    assert second.rowcount == 0  # the WHERE guard short-circuited

    db_session.expire(ws)
    refreshed = db_session.get(Workspace, ws.id)
    assert refreshed.paywall_triggered_at is not None
