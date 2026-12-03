"""Lifecycle email engine (NUM-1740).

Covers trigger evaluation (SQL, DB-side clock), the reserve-before-send
idempotency, the hard eligibility gates (verified / opted-out / fixture
domains / flag-flip window), the unsubscribe token + endpoint, and the
rendered copy invariants (unsubscribe footer in every body, booking link
where the sequence needs one).
"""

from __future__ import annotations

import uuid
from unittest.mock import patch

import bcrypt as _bcrypt
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.google_calendar_connection import GoogleCalendarConnection
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
import pytest

from app.services import lifecycle_emails as le


@pytest.fixture(autouse=True)
def _jwt_secret(monkeypatch):
    # The unsubscribe token signer refuses empty secrets at verify time;
    # dev/test environments carry no JWT_SECRET, so pin one here.
    if not settings.jwt_secret:
        monkeypatch.setattr(settings, "jwt_secret", "test-jwt-secret")


def _seed(
    db: Session,
    *,
    email: str | None = None,
    created_days_ago: float = 2,
    verified: bool = True,
    opted_out: bool = False,
) -> tuple[Workspace, User]:
    uid = uuid.uuid4()
    ws = Workspace(id=uuid.uuid4(), name="LC WS", slug=f"lc-{uid.hex[:8]}")
    db.add(ws)
    user = User(
        id=uuid.uuid4(),
        email=email or f"lc-{uid.hex[:8]}@numitest.io",
        name="Lena Carow",
        role="rep",
        password_hash=_bcrypt.hashpw(b"pw", _bcrypt.gensalt()).decode(),
        token_version=1,
    )
    db.add(user)
    db.flush()
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="member"))
    db.execute(
        sa.text(
            """
            UPDATE users
               SET created_at = NOW() - :days * INTERVAL '1 day',
                   email_verified_at = CASE WHEN :verified THEN NOW() END,
                   lifecycle_emails_opt_out_at = CASE WHEN :opted THEN NOW() END
             WHERE id = :uid
            """
        ),
        {
            "days": created_days_ago,
            "verified": verified,
            "opted": opted_out,
            "uid": user.id,
        },
    )
    db.flush()
    return ws, user


def _connect_calendar(db: Session, ws: Workspace, user: User, days_ago: float):
    db.add(
        GoogleCalendarConnection(
            id=uuid.uuid4(),
            workspace_id=ws.id,
            user_id=user.id,
            provider="google",
            refresh_token_ciphertext="x",
            scopes="cal",
            status="connected",
        )
    )
    db.flush()
    db.execute(
        sa.text(
            """
            UPDATE google_calendar_connections
               SET created_at = NOW() - :days * INTERVAL '1 day'
             WHERE workspace_id = :ws
            """
        ),
        {"days": days_ago, "ws": ws.id},
    )


def _due_keys(db: Session, user: User) -> set[str]:
    return {
        d.sequence_key for d in le.evaluate_due(db) if d.user_id == user.id
    }


def test_no_calendar_24h_targets_fresh_unconnected_signup(db_session):
    _, user = _seed(db_session, created_days_ago=2)
    assert _due_keys(db_session, user) == {le.SEQ_NO_CALENDAR_24H}


def test_too_fresh_signup_not_due_yet(db_session):
    _, user = _seed(db_session, created_days_ago=0.5)
    assert _due_keys(db_session, user) == set()


def test_flag_flip_window_excludes_old_accounts(db_session):
    _, user = _seed(db_session, created_days_ago=30)
    assert _due_keys(db_session, user) == set()


def test_unverified_optedout_and_fixture_domains_excluded(db_session):
    _, unverified = _seed(db_session, verified=False)
    _, opted = _seed(db_session, opted_out=True)
    _, qa = _seed(db_session, email=f"qa-{uuid.uuid4().hex[:6]}@acme.test")
    _, example = _seed(db_session, email=f"e-{uuid.uuid4().hex[:6]}@example.com")
    for u in (unverified, opted, qa, example):
        assert _due_keys(db_session, u) == set()


def test_connected_workspace_graduates_to_no_meeting_3d(db_session):
    ws, user = _seed(db_session, created_days_ago=5)
    _connect_calendar(db_session, ws, user, days_ago=4)
    assert _due_keys(db_session, user) == {le.SEQ_NO_MEETING_3D}


def test_recent_connection_not_due_for_no_meeting_3d(db_session):
    ws, user = _seed(db_session, created_days_ago=5)
    _connect_calendar(db_session, ws, user, days_ago=1)
    # Connected (so no calendar nag, no win-back) but not 3 days yet.
    assert _due_keys(db_session, user) == set()


def test_recorded_meeting_silences_nudges(db_session):
    ws, user = _seed(db_session, created_days_ago=6)
    db_session.execute(
        sa.text(
            "UPDATE workspaces SET first_meeting_recorded_at = NOW() WHERE id = :ws"
        ),
        {"ws": ws.id},
    )
    assert _due_keys(db_session, user) == set()


def test_first_summary_fires_cta_when_booking_url_set(
    db_session, monkeypatch
):
    ws, user = _seed(db_session, created_days_ago=2)
    db_session.execute(
        sa.text(
            """
            UPDATE workspaces
               SET first_meeting_recorded_at = NOW(),
                   first_meeting_summarized_at = NOW()
             WHERE id = :ws
            """
        ),
        {"ws": ws.id},
    )
    monkeypatch.setattr(settings, "lifecycle_booking_url", "https://cal.com/ron/15")
    assert _due_keys(db_session, user) == {le.SEQ_FIRST_SUMMARY_CTA}

    monkeypatch.setattr(settings, "lifecycle_booking_url", "")
    assert _due_keys(db_session, user) == set()


def test_winback_after_5_silent_days(db_session, monkeypatch):
    monkeypatch.setattr(settings, "lifecycle_booking_url", "https://cal.com/ron/15")
    _, user = _seed(db_session, created_days_ago=6)
    assert _due_keys(db_session, user) == {
        le.SEQ_NO_CALENDAR_24H,
        le.SEQ_WINBACK_5D,
    }


def test_send_one_reserves_once_and_marks_failed_dispatch(
    db_session, monkeypatch
):
    monkeypatch.setattr(settings, "loops_tx_lifecycle_generic_id", "tx_generic")
    _, user = _seed(db_session, created_days_ago=2)
    user_email, user_id = user.email, user.id
    (item,) = [d for d in le.evaluate_due(db_session) if d.user_id == user_id]

    with patch.object(le.email_loops, "send_transactional", return_value=True) as mock_send:
        assert le.send_one(db_session, item) is True
        # Reserved: the same (user, sequence) can never send again (the
        # duplicate INSERT rolls back and detaches nothing we rely on).
        assert le.send_one(db_session, item) is False
    assert mock_send.call_count == 1
    tx_id, email, data = mock_send.call_args.args
    assert tx_id == "tx_generic"
    assert email == user_email
    assert "/lifecycle/unsubscribe?token=" in data["body"]

    # And the user is no longer due for that sequence.
    due = {d.sequence_key for d in le.evaluate_due(db_session) if d.user_id == user_id}
    assert le.SEQ_NO_CALENDAR_24H not in due


def test_failed_dispatch_keeps_reservation_marked_undelivered(
    db_session, monkeypatch
):
    monkeypatch.setattr(settings, "loops_tx_lifecycle_generic_id", "tx_generic")
    _, user = _seed(db_session, created_days_ago=2)
    (item,) = [d for d in le.evaluate_due(db_session) if d.user_id == user.id]

    with patch.object(le.email_loops, "send_transactional", return_value=False):
        assert le.send_one(db_session, item) is False

    delivered = db_session.execute(
        sa.text(
            "SELECT delivered FROM lifecycle_email_sends WHERE user_id = :u"
        ),
        {"u": user.id},
    ).scalar()
    assert delivered is False
    # No retry: the reservation keeps the user out of the due set.
    assert _due_keys(db_session, user) == set()


def test_tick_is_a_noop_when_flag_or_template_missing(db_session, monkeypatch):
    _seed(db_session, created_days_ago=2)
    monkeypatch.setattr(settings, "lifecycle_emails_enabled", False)
    monkeypatch.setattr(settings, "loops_tx_lifecycle_generic_id", "tx")
    assert le.tick(db_session) == 0

    monkeypatch.setattr(settings, "lifecycle_emails_enabled", True)
    monkeypatch.setattr(settings, "loops_tx_lifecycle_generic_id", "")
    assert le.tick(db_session) == 0


def test_tick_sends_due_mail_when_configured(db_session, monkeypatch):
    monkeypatch.setattr(settings, "lifecycle_emails_enabled", True)
    monkeypatch.setattr(settings, "loops_tx_lifecycle_generic_id", "tx")
    _, user = _seed(db_session, created_days_ago=2)

    with patch.object(le.email_loops, "send_transactional", return_value=True):
        sent = le.tick(db_session)
    assert sent >= 1
    assert le.SEQ_NO_CALENDAR_24H not in _due_keys(db_session, user)


def test_unsubscribe_token_round_trip():
    user_id = uuid.uuid4()
    token = le.mint_unsubscribe_token(user_id)
    assert le.verify_unsubscribe_token(token) == user_id
    assert le.verify_unsubscribe_token(token + "x") is None
    assert le.verify_unsubscribe_token("garbage") is None


def test_render_sequences_carry_footer_and_booking_link(monkeypatch):
    monkeypatch.setattr(settings, "lifecycle_booking_url", "https://cal.com/ron/15")
    unsub = "https://api.example/lifecycle/unsubscribe?token=t"
    for key in (
        le.SEQ_NO_CALENDAR_24H,
        le.SEQ_NO_MEETING_3D,
        le.SEQ_FIRST_SUMMARY_CTA,
        le.SEQ_WINBACK_5D,
    ):
        subject, body = le.render_sequence(key, name="Lena Carow", unsubscribe_url=unsub)
        assert subject
        assert unsub in body
        assert "Hi Lena," in body
        assert "—" not in subject + body  # no em-dashes in shipped copy
    for key in (le.SEQ_FIRST_SUMMARY_CTA, le.SEQ_WINBACK_5D):
        _, body = le.render_sequence(key, name="Lena", unsubscribe_url=unsub)
        assert "https://cal.com/ron/15" in body


def test_unsubscribe_endpoint_stamps_opt_out(db_session):
    from app.main import app
    from app.core.database import get_db

    _, user = _seed(db_session, created_days_ago=2)
    token = le.mint_unsubscribe_token(user.id)

    app.dependency_overrides[get_db] = lambda: db_session
    try:
        client = TestClient(app)
        resp = client.get(f"/lifecycle/unsubscribe?token={token}")
        assert resp.status_code == 200
        assert "unsubscribed" in resp.text.lower()

        bad = client.get("/lifecycle/unsubscribe?token=garbage")
        assert bad.status_code == 400
    finally:
        app.dependency_overrides.pop(get_db, None)

    stamped = db_session.execute(
        sa.text(
            "SELECT lifecycle_emails_opt_out_at FROM users WHERE id = :u"
        ),
        {"u": user.id},
    ).scalar()
    assert stamped is not None
    assert _due_keys(db_session, user) == set()
