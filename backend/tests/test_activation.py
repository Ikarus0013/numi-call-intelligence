"""Activation detection (NUM-693 / NUM-423 §2).

Unit tests for ``app.services.activation``. The activated transition is
gated on two workspace timestamps:

* ``first_call_at`` — set elsewhere by ``record_processed_call``.
* ``first_coaching_viewed_at`` — set here by ``record_coaching_viewed``.

``check_and_fire_activated`` is idempotent: it stamps ``activated_at``
exactly once and emits the ``activated`` PostHog event the same number
of times.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models.user import User
from app.models.workspace import Workspace
from app.services import activation


def _load(db: Session, ws_id: uuid.UUID) -> Workspace:
    db.expire_all()
    obj = db.get(Workspace, ws_id)
    assert obj is not None
    return obj


def _load_user(db: Session, user_id: uuid.UUID) -> User:
    db.expire_all()
    obj = db.get(User, user_id)
    assert obj is not None
    return obj


def test_record_coaching_viewed_flips_once(auth_seed, db_session: Session):
    workspace, _, _ = auth_seed

    first = activation.record_coaching_viewed(db_session, workspace.id)
    db_session.commit()
    second = activation.record_coaching_viewed(db_session, workspace.id)
    db_session.commit()

    assert first is True
    assert second is False

    refreshed = _load(db_session, workspace.id)
    assert refreshed.first_coaching_viewed_at is not None


def test_check_does_not_fire_without_call_processed(auth_seed, db_session: Session):
    workspace, user, _ = auth_seed

    # Only the coaching-viewed signal is present — call_processed has not
    # happened yet (first_call_at IS NULL).
    activation.record_coaching_viewed(db_session, workspace.id)
    db_session.commit()

    with patch.object(activation.analytics, "capture") as mock_capture:
        fired = activation.check_and_fire_activated(
            db_session, workspace.id, user.id
        )

    assert fired is False
    mock_capture.assert_not_called()

    refreshed = _load(db_session, workspace.id)
    assert refreshed.activated_at is None


def test_check_does_not_fire_without_coaching_viewed(auth_seed, db_session: Session):
    workspace, user, _ = auth_seed

    db_session.execute(
        sa.text("UPDATE workspaces SET first_call_at = NOW() WHERE id = :id"),
        {"id": workspace.id},
    )
    db_session.commit()

    with patch.object(activation.analytics, "capture") as mock_capture:
        fired = activation.check_and_fire_activated(
            db_session, workspace.id, user.id
        )

    assert fired is False
    mock_capture.assert_not_called()

    refreshed = _load(db_session, workspace.id)
    assert refreshed.activated_at is None


def test_stamp_first_session_flips_once_and_emits(auth_seed, db_session: Session):
    """NUM-711: users.first_session_at + `app_first_opened` are idempotent.

    Two consecutive calls — the second must no-op even though the gate
    helper signature accepts the same args. The first must fire the
    PostHog event exactly once with workspace_id + rep_id + plan +
    seconds_since_signup.
    """
    workspace, user, _ = auth_seed

    # Force the user's created_at into the past so seconds_since_signup
    # is computable and non-zero.
    #
    # users.created_at is TIMESTAMP WITHOUT TIME ZONE and the app treats
    # its naive value as UTC (activation._seconds_since). Derive the value
    # from the DB's own transaction clock, in UTC wall time:
    # * a tz-aware Python datetime param would be cast through the session
    #   TimeZone into local wall time (e.g. +2h on a CEST machine), making
    #   seconds_since_signup come out ~ -7200s;
    # * Python "now" can land microseconds after NOW() (pinned at
    #   transaction start by the db_session fixture), truncating the
    #   45s delta down to 44.
    db_session.execute(
        sa.text(
            """
            UPDATE users
               SET created_at = (NOW() AT TIME ZONE 'UTC') - interval '45 seconds'
             WHERE id = :id
            """
        ),
        {"id": user.id},
    )
    db_session.commit()

    with patch.object(activation.analytics, "capture") as mock_capture:
        first = activation.stamp_first_session(
            db_session,
            user_id=user.id,
            workspace_id=workspace.id,
            plan="free",
            consent_attested=True,
        )
        db_session.commit()
        second = activation.stamp_first_session(
            db_session,
            user_id=user.id,
            workspace_id=workspace.id,
            plan="free",
            consent_attested=True,
        )
        db_session.commit()

    assert first is True
    assert second is False
    mock_capture.assert_called_once()

    args, kwargs = mock_capture.call_args
    assert args[0] == "app_first_opened"
    assert kwargs["workspace_id"] == str(workspace.id)
    assert kwargs["rep_id"] == str(user.id)
    assert kwargs["plan"] == "free"
    assert kwargs["consent_attested"] is True
    assert kwargs["seconds_since_signup"] is not None
    assert kwargs["seconds_since_signup"] >= 45

    refreshed = _load_user(db_session, user.id)
    assert refreshed.first_session_at is not None


def test_check_fires_once_when_both_signals_present(auth_seed, db_session: Session):
    workspace, user, _ = auth_seed

    # Set up both prerequisites: a processed call + a coaching view.
    #
    # created_at is derived from the DB's own NOW() rather than the Python
    # clock: the db_session fixture keeps the whole test inside one outer
    # transaction, so NOW() is pinned at transaction start — a Python
    # "now - 120s" lands microseconds later and the int() truncation in
    # _seconds_since turns the delta into 119. Anchoring both sides to
    # NOW() makes seconds_since_signup exactly 120, on any timezone.
    db_session.execute(
        sa.text(
            """
            UPDATE workspaces
               SET first_call_at = NOW(),
                   first_coaching_viewed_at = NOW(),
                   calls_processed = 2,
                   created_at = NOW() - interval '120 seconds'
             WHERE id = :id
            """
        ),
        {"id": workspace.id},
    )
    db_session.commit()

    with patch.object(activation.analytics, "capture") as mock_capture:
        first = activation.check_and_fire_activated(
            db_session, workspace.id, user.id
        )
        # Second invocation must no-op — activated_at is now set.
        second = activation.check_and_fire_activated(
            db_session, workspace.id, user.id
        )

    assert first is True
    assert second is False
    mock_capture.assert_called_once()

    args, kwargs = mock_capture.call_args
    assert args[0] == "activated"
    assert kwargs["workspace_id"] == str(workspace.id)
    assert kwargs["rep_id"] == str(user.id)
    assert kwargs["calls_uploaded_count"] == 2
    # seconds_since_signup is computed against the workspace's created_at
    # which we forced to be 120s in the past.
    assert kwargs["seconds_since_signup"] is not None
    assert kwargs["seconds_since_signup"] >= 120

    refreshed = _load(db_session, workspace.id)
    assert refreshed.activated_at is not None


def test_two_reps_same_workspace_fires_once(db_session: Session):
    """Two reps in the same workspace both trigger the activation check;
    the ``activated`` event fires exactly once regardless of order.

    This covers the idempotency story across concurrent callers from
    different rep IDs — the UPDATE … WHERE activated_at IS NULL guard in
    ``check_and_fire_activated`` ensures only the first writer wins.
    """
    import bcrypt as _bcrypt

    ws_uid = uuid.uuid4()
    workspace = Workspace(
        id=uuid.uuid4(),
        name="Two-Rep Workspace",
        slug=f"test-two-rep-{ws_uid.hex[:8]}",
        consent_attested=True,
        consent_copy_version="2026-05-v1",
    )
    db_session.add(workspace)

    pw_hash = _bcrypt.hashpw(b"testpass123", _bcrypt.gensalt()).decode()
    rep1 = User(
        id=uuid.uuid4(),
        email=f"rep1-{ws_uid.hex[:8]}@example.com",
        name="Rep One",
        role="rep",
        password_hash=pw_hash,
        token_version=1,
    )
    rep2 = User(
        id=uuid.uuid4(),
        email=f"rep2-{ws_uid.hex[:8]}@example.com",
        name="Rep Two",
        role="rep",
        password_hash=pw_hash,
        token_version=1,
    )
    db_session.add_all([rep1, rep2])
    db_session.flush()

    from app.models.workspace import WorkspaceMember

    db_session.add_all([
        WorkspaceMember(workspace_id=workspace.id, user_id=rep1.id, role="member"),
        WorkspaceMember(workspace_id=workspace.id, user_id=rep2.id, role="member"),
    ])

    # Arm both prerequisites.
    signup_time = datetime.now(timezone.utc) - timedelta(seconds=90)
    db_session.execute(
        sa.text(
            """
            UPDATE workspaces
               SET first_call_at = NOW(),
                   first_coaching_viewed_at = NOW(),
                   calls_processed = 1,
                   created_at = :signup
             WHERE id = :id
            """
        ),
        {"id": workspace.id, "signup": signup_time},
    )
    db_session.commit()

    with patch.object(activation.analytics, "capture") as mock_capture:
        first = activation.check_and_fire_activated(db_session, workspace.id, rep1.id)
        second = activation.check_and_fire_activated(db_session, workspace.id, rep2.id)

    assert first is True
    assert second is False
    mock_capture.assert_called_once()

    args, kwargs = mock_capture.call_args
    assert args[0] == "activated"
    assert kwargs["workspace_id"] == str(workspace.id)
    # rep_id on the event belongs to the first caller (rep1).
    assert kwargs["rep_id"] == str(rep1.id)

    refreshed = _load(db_session, workspace.id)
    assert refreshed.activated_at is not None
