"""NUM-1251 API surface: local-recorder registry + internal dispatch endpoint.

  * heartbeat upserts one live session per client id and end() closes it
    (idempotently) — the rows the dispatcher's back-off reads;
  * the internal /internal/calendar/auto-dispatch tick is service-key gated:
    unset key -> 503 (surface off), wrong key -> 401, and a valid key runs one
    dispatch tick.

The dispatcher's decision logic is covered in test_calendar_dispatcher.py; here
we only pin the HTTP contract, so the tick itself is stubbed for the authorized
case (no Google, no orchestrator).
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.api.calendar_dispatch as dispatch_api
from app.api.calendar_dispatch import router as dispatch_router
from app.api.local_recorder import router as recorder_router
from app.core.auth import get_principal
from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.local_recorder_session import LocalRecorderSession
from app.models.user import User
from app.models.workspace import Workspace


@pytest.fixture()
def seeded():
    db = SessionLocal()
    ws_id, user_id = uuid.uuid4(), uuid.uuid4()
    try:
        with with_unscoped():
            db.add(Workspace(id=ws_id, name="WS", slug=f"s-{uuid.uuid4().hex[:8]}",
                             consent_attested=True, consent_copy_version="2026-05-v1"))
            db.flush()
            db.add(User(id=user_id, email=f"u-{uuid.uuid4().hex[:8]}@example.com",
                        name="U", role="rep", password_hash="x", token_version=1))
            db.commit()
        yield {"ws": ws_id, "user": user_id}
    finally:
        cleanup = SessionLocal()
        try:
            with with_unscoped():
                cleanup.query(LocalRecorderSession).filter(
                    LocalRecorderSession.workspace_id == ws_id).delete(
                    synchronize_session=False)
                cleanup.query(User).filter(User.id == user_id).delete(
                    synchronize_session=False)
                cleanup.query(Workspace).filter(Workspace.id == ws_id).delete(
                    synchronize_session=False)
                cleanup.commit()
        finally:
            cleanup.close()
            db.close()


def _client(router, workspace_id=None, user_id=None) -> TestClient:
    app = FastAPI()
    app.include_router(router)

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    if workspace_id is not None:
        app.dependency_overrides[get_principal] = lambda: Principal(
            user_id=user_id, workspace_id=workspace_id,
            role="member", session_id=uuid.uuid4(),
        )
    return TestClient(app)


def _sessions(ws_id):
    db = SessionLocal()
    try:
        with with_unscoped():
            return db.query(LocalRecorderSession).filter(
                LocalRecorderSession.workspace_id == ws_id).all()
    finally:
        db.close()


# --- local recorder registry -------------------------------------------------


def test_heartbeat_creates_then_reuses_one_session(seeded):
    client = _client(recorder_router, seeded["ws"], seeded["user"])
    r1 = client.post("/meetings/local-recorder/heartbeat",
                     json={"client_session_id": "rec-x"})
    assert r1.status_code == 200 and r1.json()["active"] is True

    r2 = client.post("/meetings/local-recorder/heartbeat",
                     json={"client_session_id": "rec-x"})
    assert r2.status_code == 200

    rows = _sessions(seeded["ws"])
    assert len(rows) == 1  # upsert, not append
    assert rows[0].ended_at is None


def test_end_closes_session_idempotently(seeded):
    client = _client(recorder_router, seeded["ws"], seeded["user"])
    client.post("/meetings/local-recorder/heartbeat",
                json={"client_session_id": "rec-y"})
    r = client.post("/meetings/local-recorder/end",
                    json={"client_session_id": "rec-y"})
    assert r.status_code == 200 and r.json()["active"] is False
    assert _sessions(seeded["ws"])[0].ended_at is not None

    # A second end (or an end for an unknown id) is a harmless no-op.
    assert client.post("/meetings/local-recorder/end",
                       json={"client_session_id": "rec-y"}).status_code == 200
    assert client.post("/meetings/local-recorder/end",
                       json={"client_session_id": "never"}).status_code == 200


# --- internal dispatch endpoint auth ----------------------------------------


def test_dispatch_unset_service_key_is_503(monkeypatch):
    monkeypatch.setattr(settings, "auto_dispatch_service_key", "")
    r = _client(dispatch_router).post("/internal/calendar/auto-dispatch")
    assert r.status_code == 503


def test_dispatch_wrong_service_key_is_401(monkeypatch):
    monkeypatch.setattr(settings, "auto_dispatch_service_key", "s3cret")
    r = _client(dispatch_router).post(
        "/internal/calendar/auto-dispatch", headers={"X-Numi-Service-Key": "nope"})
    assert r.status_code == 401


def test_dispatch_non_ascii_key_is_401_not_500(monkeypatch):
    # NUM-1339: compare_digest over str raises TypeError on non-ASCII input, so
    # a garbage header used to 500. Bytes compare keeps it an honest 401.
    monkeypatch.setattr(settings, "auto_dispatch_service_key", "s3cret")
    r = _client(dispatch_router).post(
        "/internal/calendar/auto-dispatch",
        # bytes: httpx itself refuses to send a non-ASCII str header
        headers={b"X-Numi-Service-Key": "sécret".encode("latin-1")})
    assert r.status_code == 401


def test_dispatch_rejected_request_never_checks_out_db_session(monkeypatch):
    # NUM-1339: the key gate is a decorator dependency so an anonymous 401
    # resolves before Depends(get_db) borrows a pooled session. A get_db that
    # explodes proves it was never entered.
    monkeypatch.setattr(settings, "auto_dispatch_service_key", "s3cret")
    app = FastAPI()
    app.include_router(dispatch_router)

    def _forbidden_get_db():
        raise AssertionError("get_db must not run for a rejected tick")
        yield  # pragma: no cover

    app.dependency_overrides[get_db] = _forbidden_get_db
    r = TestClient(app).post(
        "/internal/calendar/auto-dispatch", headers={"X-Numi-Service-Key": "nope"})
    assert r.status_code == 401


def test_dispatch_valid_key_but_no_orchestrator_is_503(monkeypatch):
    monkeypatch.setattr(settings, "auto_dispatch_service_key", "s3cret")
    monkeypatch.setattr(settings, "vexa_orchestrator_base_url", "")
    r = _client(dispatch_router).post(
        "/internal/calendar/auto-dispatch", headers={"X-Numi-Service-Key": "s3cret"})
    assert r.status_code == 503


def test_dispatch_valid_key_runs_tick(monkeypatch):
    monkeypatch.setattr(settings, "auto_dispatch_service_key", "s3cret")
    monkeypatch.setattr(settings, "vexa_orchestrator_base_url", "http://orch.test")

    class _Result:
        dispatched = 0
        connection_errors = 0

        def summary(self):
            return {"connections": 0, "dispatched": 0, "actions": {}}

    called = {}

    def _fake_dispatch(db):
        called["yes"] = True
        return _Result()

    monkeypatch.setattr(dispatch_api, "dispatch_due", _fake_dispatch)
    r = _client(dispatch_router).post(
        "/internal/calendar/auto-dispatch", headers={"X-Numi-Service-Key": "s3cret"})
    assert r.status_code == 200
    assert called.get("yes") is True
    assert r.json()["connections"] == 0
