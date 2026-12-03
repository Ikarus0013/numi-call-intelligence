"""NUM-1400 per-workspace monthly meeting quota (MEETING_MONTHLY_QUOTA).

Enforcement points under test, each against a real Postgres session (same
recipe as test_bot_invite.py — bare FastAPI app, dependency overrides, fake
orchestrator httpx client):

POST /meetings/invite (bot dispatch)
  - at cap → 429 meeting_quota_exceeded, orchestrator NEVER called
  - under cap → 201 (dispatch proceeds)
  - another workspace's invites don't count
  - quota 0 (default) → disabled

POST /meetings/upload (human sessions)
  - at cap → 429 before the body is processed
  - sample meetings (is_sample) don't count
  - last month's meetings don't count
  - bot-capture forwards (role=bot_uploader) are EXEMPT — their dispatch was
    already gated; refusing a recorded capture would only drop audio

The non-429 upload cases use a .txt file: reaching the 422 unsupported-type
error proves the request passed the quota gate without needing MinIO.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import bot_invite
from app.api.bot_invite import router as bot_invite_router
from app.api.meetings import router as meetings_router
from app.api.upload_deps import BOT_UPLOADER_ROLE, get_upload_principal
from app.core.auth import get_principal
from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.main import _meeting_quota_handler
from app.models.bot_invite import BotInvite
from app.models.meeting import Meeting
from app.models.user import User
from app.models.workspace import Workspace
from app.services.meeting_quota import MeetingQuotaExceeded


# --- fake orchestrator (same shape as test_bot_invite.py) --------------------

class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx

            raise httpx.HTTPStatusError(
                f"{self.status_code}", request=None, response=None
            )


class _FakeClient:
    calls: list[tuple[str, str]] = []
    handler = None

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def _dispatch(self, method, url):
        _FakeClient.calls.append((method, url))
        handler = _FakeClient.handler
        if handler is None:
            import httpx

            raise httpx.ConnectError("orchestrator unreachable")
        return handler(method, url)

    def post(self, url, **kw):
        return self._dispatch("POST", url)

    def get(self, url, **kw):
        return self._dispatch("GET", url)


@pytest.fixture(autouse=True)
def _wire_fake(monkeypatch):
    monkeypatch.setattr(bot_invite.httpx, "Client", _FakeClient)
    monkeypatch.setattr(settings, "vexa_orchestrator_base_url", "http://orch.test")
    monkeypatch.setattr(settings, "vexa_orchestrator_key", "")
    _FakeClient.handler = lambda method, url: _FakeResponse(
        200,
        {"session": {"id": "sess-" + uuid.uuid4().hex[:8], "state": "joining",
                     "raw_status": "requested", "error": None,
                     "announce_posted": False, "announce_method": None}},
    )
    _FakeClient.calls = []
    yield
    _FakeClient.handler = None
    _FakeClient.calls = []


# --- seed --------------------------------------------------------------------

@pytest.fixture()
def seeded():
    db = SessionLocal()
    ids: dict = {}
    try:
        ws_a = Workspace(id=uuid.uuid4(), name="Quota A", slug=f"qa-{uuid.uuid4().hex[:8]}",
                         consent_attested=True, consent_copy_version="2026-05-v1")
        ws_b = Workspace(id=uuid.uuid4(), name="Quota B", slug=f"qb-{uuid.uuid4().hex[:8]}",
                         consent_attested=True, consent_copy_version="2026-05-v1")
        db.add(ws_a)
        db.add(ws_b)
        db.flush()
        user_a = User(id=uuid.uuid4(), email=f"qa-{uuid.uuid4().hex[:8]}@example.com",
                      name="QA", role="manager", password_hash="x", token_version=1)
        db.add(user_a)
        db.commit()
        ids = {"ws_a": ws_a.id, "ws_b": ws_b.id, "user_a": user_a.id}
        yield ids
    finally:
        cleanup = SessionLocal()
        try:
            with with_unscoped():
                if ids:
                    cleanup.query(Meeting).filter(
                        Meeting.workspace_id.in_([ids["ws_a"], ids["ws_b"]])
                    ).delete(synchronize_session=False)
                    cleanup.query(BotInvite).filter(
                        BotInvite.workspace_id.in_([ids["ws_a"], ids["ws_b"]])
                    ).delete(synchronize_session=False)
                cleanup.commit()
        except Exception:
            cleanup.rollback()
        finally:
            cleanup.close()
        db.close()


def _seed_invites(workspace_id, n, *, days_ago: int = 0):
    db = SessionLocal()
    try:
        when = datetime.now(timezone.utc) - timedelta(days=days_ago)
        for _ in range(n):
            db.add(BotInvite(
                id=uuid.uuid4(), workspace_id=workspace_id,
                session_id="sess-" + uuid.uuid4().hex[:8],
                meeting_url="https://meet.example/x", platform="teams",
                created_at=when, updated_at=when,
            ))
        db.commit()
    finally:
        db.close()


def _seed_meetings(workspace_id, n, *, is_sample: bool = False, days_ago: int = 0):
    db = SessionLocal()
    try:
        # meetings.created_at is a NAIVE UTC timestamp (unlike bot_invites).
        when = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days_ago)
        for _ in range(n):
            db.add(Meeting(
                id=uuid.uuid4(), workspace_id=workspace_id,
                status="done", is_sample=is_sample, created_at=when,
            ))
        db.commit()
    finally:
        db.close()


def _client(workspace_id, user_id, *, role: str = "member") -> TestClient:
    app = FastAPI()
    app.include_router(bot_invite_router)
    app.include_router(meetings_router)
    app.add_exception_handler(MeetingQuotaExceeded, _meeting_quota_handler)

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def _principal():
        return Principal(
            user_id=user_id, workspace_id=workspace_id,
            role=role, session_id=uuid.uuid4(),
        )

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_principal] = _principal
    app.dependency_overrides[get_upload_principal] = _principal
    return TestClient(app)


def _upload(client: TestClient, filename: str = "a.txt", **params):
    return client.post(
        "/meetings/upload",
        params=params or None,
        files={"file": (filename, b"xx", "application/octet-stream")},
    )


# --- bot dispatch ------------------------------------------------------------

def test_dispatch_blocked_at_cap_never_reaches_orchestrator(seeded, monkeypatch):
    monkeypatch.setattr(settings, "meeting_monthly_quota", 2)
    _seed_invites(seeded["ws_a"], 2)
    resp = _client(seeded["ws_a"], seeded["user_a"]).post(
        "/meetings/invite", json={"meeting_url": "https://teams.microsoft.com/l/x"}
    )
    assert resp.status_code == 429
    body = resp.json()
    assert body["error"] == "meeting_quota_exceeded"
    assert body["quota"] == {"used": 2, "limit": 2}
    assert _FakeClient.calls == []


def test_dispatch_allowed_under_cap(seeded, monkeypatch):
    monkeypatch.setattr(settings, "meeting_monthly_quota", 2)
    _seed_invites(seeded["ws_a"], 1)
    resp = _client(seeded["ws_a"], seeded["user_a"]).post(
        "/meetings/invite", json={"meeting_url": "https://teams.microsoft.com/l/x"}
    )
    assert resp.status_code == 201


def test_dispatch_ignores_other_workspaces(seeded, monkeypatch):
    monkeypatch.setattr(settings, "meeting_monthly_quota", 2)
    _seed_invites(seeded["ws_b"], 5)
    resp = _client(seeded["ws_a"], seeded["user_a"]).post(
        "/meetings/invite", json={"meeting_url": "https://teams.microsoft.com/l/x"}
    )
    assert resp.status_code == 201


def test_dispatch_quota_zero_is_disabled(seeded, monkeypatch):
    monkeypatch.setattr(settings, "meeting_monthly_quota", 0)
    _seed_invites(seeded["ws_a"], 50)
    resp = _client(seeded["ws_a"], seeded["user_a"]).post(
        "/meetings/invite", json={"meeting_url": "https://teams.microsoft.com/l/x"}
    )
    assert resp.status_code == 201


# --- human upload ------------------------------------------------------------

def test_upload_blocked_at_cap(seeded, monkeypatch):
    monkeypatch.setattr(settings, "meeting_monthly_quota", 1)
    _seed_meetings(seeded["ws_a"], 1)
    resp = _upload(_client(seeded["ws_a"], seeded["user_a"]))
    assert resp.status_code == 429
    assert resp.json()["error"] == "meeting_quota_exceeded"


def test_upload_sample_meetings_do_not_count(seeded, monkeypatch):
    monkeypatch.setattr(settings, "meeting_monthly_quota", 1)
    _seed_meetings(seeded["ws_a"], 1, is_sample=True)
    # Past the quota gate → fails on the .txt extension, not on quota.
    resp = _upload(_client(seeded["ws_a"], seeded["user_a"]))
    assert resp.status_code == 422
    assert "Unsupported file type" in resp.json()["detail"]


def test_upload_last_month_does_not_count(seeded, monkeypatch):
    monkeypatch.setattr(settings, "meeting_monthly_quota", 1)
    _seed_meetings(seeded["ws_a"], 3, days_ago=45)
    resp = _upload(_client(seeded["ws_a"], seeded["user_a"]))
    assert resp.status_code == 422
    assert "Unsupported file type" in resp.json()["detail"]


def test_bot_capture_forward_is_exempt(seeded, monkeypatch):
    monkeypatch.setattr(settings, "meeting_monthly_quota", 1)
    _seed_meetings(seeded["ws_a"], 5)
    db = SessionLocal()
    try:
        db.add(BotInvite(
            id=uuid.uuid4(), workspace_id=seeded["ws_a"],
            created_by_user_id=seeded["user_a"],
            session_id="sess-exempt", native_meeting_id="nmi-exempt",
            capture_nonce="nonce-exempt",
            meeting_url="https://meet.example/x", platform="teams",
        ))
        db.commit()
    finally:
        db.close()
    client = _client(seeded["ws_a"], seeded["user_a"], role=BOT_UPLOADER_ROLE)
    # Past the (skipped) quota gate → fails on the .txt extension, proving the
    # over-cap workspace did NOT get a 429 on the capture path.
    resp = _upload(client, native_meeting_id="nmi-exempt", capture_nonce="nonce-exempt")
    assert resp.status_code == 422
    assert "Unsupported file type" in resp.json()["detail"]
