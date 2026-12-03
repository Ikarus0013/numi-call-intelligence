"""Unit tests for /onboarding/avv endpoints (NUM-412).

Coverage
--------
GET /onboarding/avv
  - happy path → 200 with DE + EN bodies and current AVV_VERSION

POST /onboarding/avv/sign
  - happy path → 201; signature stored; workspace stamped with version + timestamp
  - version mismatch → 409 (stale client guard)
  - idempotent re-POST returns the same signature without writing a duplicate row
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api import onboarding as onboarding_module
from app.api.deps import current_onboarding_user_id, get_db
from app.core.config import settings
from app.legal.avv import AVV_DOCUMENT
from app.main import app
from app.models.avv_signature import AVVSignature
from app.models.user import User
from app.models.workspace import Workspace


USER_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
WORKSPACE_ID = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")

_NOW = datetime.now(timezone.utc)

client = TestClient(app)


class _FakeQuery:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = list(rows)

    def filter(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def order_by(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def first(self) -> Any | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[Any]:
        return list(self._rows)


class FakeDB:
    def __init__(self, rows: dict[type, list[Any]] | None = None) -> None:
        self.rows: dict[type, list[Any]] = rows or {}
        self.committed = False

    def query(self, target) -> _FakeQuery:
        return _FakeQuery(self.rows.get(target, []))

    def add(self, obj: Any) -> None:
        self.rows.setdefault(type(obj), []).append(obj)

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        return None

    def refresh(self, obj: Any) -> None:
        return None

    def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _stub_posthog(monkeypatch):
    monkeypatch.setattr(
        "app.core.posthog_client.capture",
        lambda **kwargs: None,
        raising=False,
    )


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(current_onboarding_user_id, None)


@pytest.fixture(autouse=True)
def _stub_avv_background(monkeypatch):
    """Don't try to render PDF + email Loops during the unit test."""
    monkeypatch.setattr(
        onboarding_module,
        "_build_and_email_avv_pdf",
        lambda *args, **kwargs: None,
    )


def _use_db(db: FakeDB) -> None:
    app.dependency_overrides[get_db] = lambda: db


def _use_user(user_id: uuid.UUID = USER_ID) -> None:
    app.dependency_overrides[current_onboarding_user_id] = lambda: user_id


def _make_user() -> User:
    return User(
        id=USER_ID,
        email="alice@example.com",
        name="Alice",
        role="manager",
        password_hash="x",
        token_version=1,
        is_active=True,
        email_verified_at=_NOW,
        active_workspace_id=WORKSPACE_ID,
    )


def _make_workspace() -> Workspace:
    return Workspace(
        id=WORKSPACE_ID,
        name="Acme GmbH",
        slug="acme-gmbh",
        paywall_enabled=True,
        calls_processed=0,
        consent_attested=True,
        consent_attested_at=_NOW,
        consent_attested_by_user_id=USER_ID,
        consent_copy_version="consent.v1.2026-05-29",
    )


def test_get_avv_returns_both_bodies_and_version():
    db = FakeDB(rows={User: [_make_user()]})
    _use_db(db)
    _use_user()

    resp = client.get("/onboarding/avv")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["version"] == AVV_DOCUMENT.version
    assert "Auftragsverarbeitungsvereinbarung" in body["body_de"]
    assert "Data Processing Agreement" in body["body_en"]
    assert body["provider_name"].startswith("Ron Junior van Cann")
    # The pre-registration placeholders must NOT leak through to the client.
    assert "[ANBIETER]" not in body["body_de"]
    assert "[ADRESSE]" not in body["body_de"]


def test_sign_avv_records_signature_and_stamps_workspace():
    workspace = _make_workspace()
    db = FakeDB(rows={User: [_make_user()], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/avv/sign",
        json={"locale": "de", "avv_version": AVV_DOCUMENT.version},
    )

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["signature"]["avv_version"] == AVV_DOCUMENT.version
    assert body["signature"]["locale"] == "de"

    sigs = db.rows.get(AVVSignature, [])
    assert len(sigs) == 1
    assert sigs[0].workspace_id == WORKSPACE_ID
    assert sigs[0].user_id == USER_ID
    assert sigs[0].avv_version == AVV_DOCUMENT.version

    # Denormalised workspace columns stamped.
    assert workspace.avv_signed_version == AVV_DOCUMENT.version
    assert workspace.avv_signed_at is not None
    assert workspace.avv_signed_by_user_id == USER_ID


def test_sign_avv_rejects_stale_version():
    db = FakeDB(rows={User: [_make_user()], Workspace: [_make_workspace()]})
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/avv/sign",
        json={"locale": "de", "avv_version": "avv.v0.stale"},
    )

    assert resp.status_code == 409, resp.text
    # No row written when version is stale.
    assert AVVSignature not in db.rows or db.rows[AVVSignature] == []


def test_sign_avv_is_idempotent_on_existing_version():
    existing = AVVSignature(
        id=uuid.uuid4(),
        workspace_id=WORKSPACE_ID,
        user_id=USER_ID,
        signed_at=_NOW,
        avv_version=AVV_DOCUMENT.version,
        locale="de",
        ip_address=None,
        user_agent=None,
    )
    db = FakeDB(
        rows={
            User: [_make_user()],
            Workspace: [_make_workspace()],
            AVVSignature: [existing],
        }
    )
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/avv/sign",
        json={"locale": "en", "avv_version": AVV_DOCUMENT.version},
    )

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["signature"]["id"] == str(existing.id)
    # No second row inserted.
    assert len(db.rows[AVVSignature]) == 1
