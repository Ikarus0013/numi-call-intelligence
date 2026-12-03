"""Unit tests for the Cal.com booking webhook (NUM-671).

Covers the four Done-when conditions from the issue:

1. Forged X-Cal-Signature-256 ⇒ 401, no DB write, no analytics event.
2. BOOKING_CREATED for a known rep email ⇒ paywall_unlocked_at set,
   plan='pilot', meeting_booked event emitted, body {ok, unlocked:true}.
3. Booking for an unknown attendee email ⇒ 200 {unlocked:false}, warning
   logged, no UPDATE on workspaces (and so no analytics event).
4. Replaying the same payload ⇒ 200 {unlocked:false} on the second hit
   because the WHERE paywall_unlocked_at IS NULL guard short-circuits.

The /webhooks/cal route does signature verification → JSON parse →
attendee lookup → idempotent SQL UPDATE → analytics.capture. We stub
``analytics.capture`` and use a FakeDB so the tests run without Postgres.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember


REP_EMAIL = "rep@example.com"
WORKSPACE_ID = uuid.UUID("66666666-6666-6666-6666-666666666666")
REP_ID = uuid.UUID("77777777-7777-7777-7777-777777777777")
TEST_SECRET = "test-cal-secret-v1"


# ---------------------------------------------------------------------------
# FakeDB: returns the configured rep on `query(User)`, counts SQL UPDATEs
# ---------------------------------------------------------------------------


class _FakeResult:
    def __init__(self, rowcount: int):
        self.rowcount = rowcount


class _FakeQuery:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def first(self):
        return self._rows[0] if self._rows else None


class FakeDB:
    """Stand-in Session that records UPDATEs against `workspaces`.

    The Cal webhook handler issues exactly one parameterised UPDATE per
    booking; the FakeDB returns a configurable rowcount so tests can
    simulate the idempotent replay (rowcount=0).
    """

    def __init__(
        self,
        *,
        rep: User | None,
        member: WorkspaceMember | None,
        update_rowcounts: list[int] | None = None,
    ):
        self._rep = rep
        self._member = member
        self._update_rowcounts = list(update_rowcounts or [1])
        self.executed_statements: list[tuple[str, dict]] = []
        self.commit_count = 0

    def query(self, model):
        if model is User and self._rep is not None:
            return _FakeQuery([self._rep])
        if model is WorkspaceMember and self._member is not None:
            return _FakeQuery([self._member])
        return _FakeQuery([])

    def execute(self, statement, params=None):
        self.executed_statements.append((str(statement), dict(params or {})))
        rowcount = self._update_rowcounts.pop(0) if self._update_rowcounts else 0
        return _FakeResult(rowcount)

    def commit(self):
        self.commit_count += 1


# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------


def _rep() -> User:
    return User(
        id=REP_ID,
        email=REP_EMAIL,
        name="Cal Rep",
        role="rep",
        active_workspace_id=WORKSPACE_ID,
    )


def _member() -> WorkspaceMember:
    return WorkspaceMember(
        workspace_id=WORKSPACE_ID,
        user_id=REP_ID,
        role="member",
        created_at=datetime(2026, 5, 1, tzinfo=timezone.utc),
    )


def _booking_payload(email: str = REP_EMAIL, uid: str = "BOOK-123") -> dict:
    return {
        "triggerEvent": "BOOKING_CREATED",
        "createdAt": "2026-06-01T10:15:00Z",
        "payload": {
            "uid": uid,
            "startTime": "2026-06-02T14:00:00Z",
            "attendees": [{"email": email}],
            "organizer": {"email": "founder@numigtm.com"},
        },
    }


def _sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture()
def cal_secret():
    """Force CAL_WEBHOOK_SECRET=TEST_SECRET for the duration of one test."""
    prev = settings.cal_webhook_secret
    settings.cal_webhook_secret = TEST_SECRET
    yield TEST_SECRET
    settings.cal_webhook_secret = prev


@pytest.fixture()
def use_db():
    """Yield a setter that installs a FakeDB as the get_db override."""
    holder: dict = {}

    def _set(fake: FakeDB):
        holder["db"] = fake
        app.dependency_overrides[get_db] = lambda: fake

    yield _set
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture()
def captured_events():
    """Patch analytics.capture so tests can assert on emitted events."""
    with patch("app.api.webhooks.analytics.capture") as mock:
        yield mock


client = TestClient(app)


# ---------------------------------------------------------------------------
# 1. Signature verification rejects forged payloads with 401
# ---------------------------------------------------------------------------


def test_forged_signature_returns_401(cal_secret, use_db, captured_events):
    fake = FakeDB(rep=_rep(), member=_member())
    use_db(fake)

    body = json.dumps(_booking_payload()).encode()
    bad_sig = "0" * 64  # right shape, wrong value

    resp = client.post(
        "/webhooks/cal",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Cal-Signature-256": bad_sig,
        },
    )

    assert resp.status_code == 401
    assert fake.executed_statements == []
    assert fake.commit_count == 0
    captured_events.assert_not_called()


def test_missing_signature_returns_401(cal_secret, use_db, captured_events):
    fake = FakeDB(rep=_rep(), member=_member())
    use_db(fake)

    body = json.dumps(_booking_payload()).encode()

    resp = client.post(
        "/webhooks/cal",
        content=body,
        headers={"Content-Type": "application/json"},
    )

    assert resp.status_code == 401
    assert fake.executed_statements == []
    captured_events.assert_not_called()


# ---------------------------------------------------------------------------
# 2. Known rep email ⇒ paywall_unlocked_at + plan='pilot' + meeting_booked
# ---------------------------------------------------------------------------


def test_known_rep_email_unlocks_and_emits_event(cal_secret, use_db, captured_events):
    fake = FakeDB(rep=_rep(), member=_member(), update_rowcounts=[1])
    use_db(fake)

    payload = _booking_payload(email=REP_EMAIL.upper())  # case-insensitive match
    body = json.dumps(payload).encode()
    sig = _sign(cal_secret, body)

    resp = client.post(
        "/webhooks/cal",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Cal-Signature-256": sig,
        },
    )

    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "unlocked": True}

    # exactly one UPDATE on workspaces, parameterised with the workspace id
    assert len(fake.executed_statements) == 1
    sql, params = fake.executed_statements[0]
    assert "UPDATE workspaces" in sql
    assert "paywall_unlocked_at = NOW()" in sql
    assert "plan = 'pilot'" in sql
    assert "paywall_unlocked_at IS NULL" in sql  # idempotency guard
    assert params == {"ws_id": WORKSPACE_ID}
    assert fake.commit_count == 1

    # NUM-712: cal webhook fires TWO events — meeting_booked first, then
    # paywall_unlocked. Both share the workspace/rep/plan context.
    assert captured_events.call_count == 2

    meeting_call = captured_events.call_args_list[0]
    assert meeting_call.args[0] == "meeting_booked"
    assert meeting_call.kwargs["workspace_id"] == str(WORKSPACE_ID)
    assert meeting_call.kwargs["rep_id"] == str(REP_ID)
    assert meeting_call.kwargs["cal_booking_id"] == "BOOK-123"
    # NUM-712 taxonomy: prop renamed booked_at → booked_for_at.
    assert meeting_call.kwargs["booked_for_at"].startswith("2026-06-02T14:00:00")
    assert "booked_at" not in meeting_call.kwargs

    unlock_call = captured_events.call_args_list[1]
    assert unlock_call.args[0] == "paywall_unlocked"
    assert unlock_call.kwargs["workspace_id"] == str(WORKSPACE_ID)
    assert unlock_call.kwargs["rep_id"] == str(REP_ID)
    assert unlock_call.kwargs["unlocked_via"] == "cal_webhook"


# ---------------------------------------------------------------------------
# 3. Unknown attendee email ⇒ 200 {unlocked:false}, no DB write, no event
# ---------------------------------------------------------------------------


def test_unknown_email_returns_200_with_unlocked_false(
    cal_secret, use_db, captured_events, caplog
):
    fake = FakeDB(rep=None, member=None)  # query(User).first() ⇒ None
    use_db(fake)

    payload = _booking_payload(email="stranger@elsewhere.com")
    body = json.dumps(payload).encode()
    sig = _sign(cal_secret, body)

    with caplog.at_level("WARNING", logger="app.api.webhooks"):
        resp = client.post(
            "/webhooks/cal",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Cal-Signature-256": sig,
            },
        )

    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "unlocked": False}
    assert fake.executed_statements == []  # no UPDATE
    assert fake.commit_count == 0
    captured_events.assert_not_called()
    assert any(
        "no rep matches attendees" in rec.message for rec in caplog.records
    ), "expected a 'no rep matches' warning"


# ---------------------------------------------------------------------------
# 4. Replay ⇒ second hit is a no-op (rowcount=0)
# ---------------------------------------------------------------------------


def test_replay_is_idempotent(cal_secret, use_db, captured_events):
    # First call: rowcount=1 (real unlock). Second call: rowcount=0
    # because the WHERE paywall_unlocked_at IS NULL guard now misses.
    fake = FakeDB(rep=_rep(), member=_member(), update_rowcounts=[1, 0])
    use_db(fake)

    body = json.dumps(_booking_payload()).encode()
    sig = _sign(cal_secret, body)
    headers = {
        "Content-Type": "application/json",
        "X-Cal-Signature-256": sig,
    }

    first = client.post("/webhooks/cal", content=body, headers=headers)
    second = client.post("/webhooks/cal", content=body, headers=headers)

    assert first.status_code == 200
    assert first.json() == {"ok": True, "unlocked": True}
    assert second.status_code == 200
    assert second.json() == {"ok": True, "unlocked": False}

    # Two UPDATEs attempted (one per request). The first unlock fires
    # both meeting_booked + paywall_unlocked (NUM-712); the replay no-ops
    # before either is emitted. Total: 2 events.
    assert len(fake.executed_statements) == 2
    assert captured_events.call_count == 2
    fired = [c.args[0] for c in captured_events.call_args_list]
    assert fired == ["meeting_booked", "paywall_unlocked"]


# ---------------------------------------------------------------------------
# 5. Non-BOOKING_CREATED triggers are ignored
# ---------------------------------------------------------------------------


def test_ignores_non_booking_created_triggers(cal_secret, use_db, captured_events):
    fake = FakeDB(rep=_rep(), member=_member())
    use_db(fake)

    payload = _booking_payload()
    payload["triggerEvent"] = "BOOKING_RESCHEDULED"
    body = json.dumps(payload).encode()
    sig = _sign(cal_secret, body)

    resp = client.post(
        "/webhooks/cal",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Cal-Signature-256": sig,
        },
    )

    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "unlocked": False}
    assert fake.executed_statements == []
    captured_events.assert_not_called()
