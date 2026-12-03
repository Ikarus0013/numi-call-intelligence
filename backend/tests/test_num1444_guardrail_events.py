"""NUM-1444 open-signup flip: guardrail observability + signup_mode.

Confirms the gate-6 guardrails emit their PostHog abuse/demand events when
tripped (so the Launch dashboard shows abuse pressure), and that the public
signup-status endpoint reports the live mode for the client-side signup_mode
property. Uses the same fakeredis + FakeDB harness as test_signup_guardrails
so no real Postgres is needed.

Events under test
-----------------
  killswitch_blocked      SIGNUP_MODE != open  (password + google surfaces)
  signup_rate_limited     11th signup/hour/IP  (hashed IP, never raw)
  meeting_quota_blocked   workspace at monthly cap (upload + dispatch)
  signup_status           GET /auth/signup/status -> {mode}
"""

from __future__ import annotations

import uuid
from typing import Any

import fakeredis
import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_db
from app.core.rate_limit import _SIGNUP_IP_LIMIT, set_client
from app.main import app
from app.services import analytics, meeting_quota

client = TestClient(app)


def _body(n: int = 0) -> dict:
    return {
        "email": f"num1444-{n}@example.com",
        "password": "Str0ng-Passw0rd!",
        "name": "Guard",
    }


class _FakeQuery:
    def filter(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def first(self) -> Any | None:
        return None


class _FakeDB:
    def __init__(self) -> None:
        self.added: list[Any] = []

    def query(self, model) -> _FakeQuery:
        return _FakeQuery()

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        pass

    def commit(self) -> None:
        pass

    def close(self) -> None:
        pass


@pytest.fixture()
def fake_redis():
    r = fakeredis.FakeRedis()
    set_client(r)
    yield r
    r.flushall()
    set_client(None)


@pytest.fixture()
def fake_db():
    db = _FakeDB()
    app.dependency_overrides[get_db] = lambda: db
    yield db
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture()
def captured(monkeypatch):
    """Record every analytics.capture_guardrail(...) call as (event, kwargs)."""
    calls: list[tuple[str, dict]] = []

    def _rec(event: str, **kwargs: Any) -> None:
        calls.append((event, kwargs))

    monkeypatch.setattr(analytics, "capture_guardrail", _rec)
    return calls


# ---------------------------------------------------------------------------
# GET /auth/signup/status
# ---------------------------------------------------------------------------


def test_signup_status_reports_open(monkeypatch):
    monkeypatch.delenv("SIGNUP_MODE", raising=False)
    resp = client.get("/auth/signup/status")
    assert resp.status_code == 200
    assert resp.json() == {"mode": "open"}


def test_signup_status_reports_invite_only(monkeypatch):
    monkeypatch.setenv("SIGNUP_MODE", "invite_only")
    resp = client.get("/auth/signup/status")
    assert resp.status_code == 200
    assert resp.json() == {"mode": "invite_only"}


# ---------------------------------------------------------------------------
# killswitch_blocked
# ---------------------------------------------------------------------------


def test_killswitch_blocked_event_fires_on_closed_signup(monkeypatch, captured):
    monkeypatch.setenv("SIGNUP_MODE", "invite_only")
    resp = client.post("/auth/signup", json=_body())
    assert resp.status_code == 403
    assert ("killswitch_blocked", {"surface": "password_signup"}) in captured


def test_clean_open_signup_emits_no_guardrail_events(monkeypatch, captured, fake_redis, fake_db):
    monkeypatch.delenv("SIGNUP_MODE", raising=False)
    resp = client.post("/auth/signup", json=_body())
    assert resp.status_code == 204
    assert captured == []


# ---------------------------------------------------------------------------
# signup_rate_limited (hashed IP, never raw)
# ---------------------------------------------------------------------------


def test_signup_rate_limited_event_fires_after_limit(monkeypatch, captured, fake_redis, fake_db):
    monkeypatch.delenv("SIGNUP_MODE", raising=False)
    for n in range(_SIGNUP_IP_LIMIT):
        assert client.post("/auth/signup", json=_body(n)).status_code == 204
    assert captured == []  # nothing tripped yet

    resp = client.post("/auth/signup", json=_body(99))
    assert resp.status_code == 429
    events = [e for e, _ in captured]
    assert events == ["signup_rate_limited"]
    _, kwargs = captured[0]
    assert kwargs["surface"] == "password_signup"
    # The raw IP must never leave the process — only a fingerprint.
    assert "ip_hash" in kwargs
    assert kwargs["ip_hash"] not in ("", "0.0.0.0", "testclient")
    assert len(kwargs["ip_hash"]) == 16


# ---------------------------------------------------------------------------
# meeting_quota_blocked (both counters)
# ---------------------------------------------------------------------------


class _CountQuery:
    """query(...).filter(...).scalar() -> a fixed over-limit count."""

    def __init__(self, count: int) -> None:
        self._count = count

    def filter(self, *args, **kwargs) -> "_CountQuery":
        return self

    def scalar(self) -> int:
        return self._count


class _CountDB:
    def __init__(self, count: int) -> None:
        self._count = count

    def query(self, *args, **kwargs) -> _CountQuery:
        return _CountQuery(self._count)


@pytest.mark.parametrize(
    "fn,source",
    [
        (meeting_quota.check_upload_quota, "upload"),
        (meeting_quota.check_dispatch_quota, "dispatch"),
    ],
)
def test_meeting_quota_blocked_event_fires(monkeypatch, captured, fn, source):
    monkeypatch.setattr(meeting_quota.settings, "meeting_monthly_quota", 5)
    ws_id = uuid.uuid4()
    with pytest.raises(meeting_quota.MeetingQuotaExceeded):
        fn(_CountDB(5), ws_id)

    assert len(captured) == 1
    event, kwargs = captured[0]
    assert event == "meeting_quota_blocked"
    assert kwargs["source"] == source
    assert kwargs["workspace_id"] == str(ws_id)
    assert kwargs["used"] == 5
    assert kwargs["limit"] == 5


def test_meeting_quota_under_limit_emits_nothing(monkeypatch, captured):
    monkeypatch.setattr(meeting_quota.settings, "meeting_monthly_quota", 5)
    meeting_quota.check_upload_quota(_CountDB(4), uuid.uuid4())  # no raise
    assert captured == []
