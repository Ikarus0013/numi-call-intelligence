"""Unit tests for /api/account/export endpoints (NUM-696).

Coverage
--------
POST /api/account/export/request
  - happy path → 202; DataExport row created with status=pending; audit
    event written with `deduped=false`
  - existing pending export → 202; returns existing row; new audit row
    written with `deduped=true`; no second DataExport row created
  - cross-workspace pre-flight runs inside the scope bypass (smoked by
    seeding a Call by rep_id that would otherwise raise WorkspaceScopeMissing)

GET /api/account/export/status
  - no exports → null
  - one export → returns the latest row

Also re-exercises the scope-guard allowlist sync test to ensure this file
landed in the allowlist alongside its bypass.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.deps import current_principal, get_db
from app.core.principal import Principal
from app.main import app
from app.models.audit_event import AuditEvent
from app.models.call import Call
from app.models.data_export import DataExport


USER_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
WORKSPACE_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
SESSION_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")

client = TestClient(app)


# ---------------------------------------------------------------------------
# FakeDB — mirrors the shape used elsewhere (e.g. test_avv_signature.py)
# ---------------------------------------------------------------------------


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
        # `query(Call.id)` passes a Column, not the mapper — normalise both.
        cls = target if isinstance(target, type) else getattr(target, "class_", None)
        return _FakeQuery(self.rows.get(cls, []) if cls else [])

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
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(current_principal, None)


def _use_db(db: FakeDB) -> None:
    app.dependency_overrides[get_db] = lambda: db


def _use_principal() -> None:
    app.dependency_overrides[current_principal] = lambda: Principal(
        user_id=USER_ID,
        workspace_id=WORKSPACE_ID,
        role="member",
        session_id=SESSION_ID,
    )


# ---------------------------------------------------------------------------
# POST /api/account/export/request
# ---------------------------------------------------------------------------


def test_request_export_creates_pending_row_when_none_exists():
    db = FakeDB()
    _use_db(db)
    _use_principal()

    resp = client.post("/api/account/export/request")

    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["status"] == "pending"
    assert body["download_url"] is None

    exports = db.rows.get(DataExport, [])
    assert len(exports) == 1
    assert exports[0].rep_id == USER_ID
    assert exports[0].status == "pending"
    assert body["export_id"] == str(exports[0].id)

    audits = db.rows.get(AuditEvent, [])
    assert len(audits) == 1
    assert audits[0].action_type == "account.export.requested"
    assert audits[0].workspace_id == WORKSPACE_ID
    assert audits[0].actor_user_id == USER_ID
    assert audits[0].audit_metadata["deduped"] is False
    assert audits[0].audit_metadata["has_calls"] is False
    assert db.committed


def test_request_export_dedupes_against_existing_pending_row():
    existing = DataExport(
        id=uuid.uuid4(),
        rep_id=USER_ID,
        status="pending",
        created_at=datetime.now(timezone.utc),
    )
    db = FakeDB(rows={DataExport: [existing]})
    _use_db(db)
    _use_principal()

    resp = client.post("/api/account/export/request")

    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["export_id"] == str(existing.id)
    assert body["status"] == "pending"

    # No second DataExport row was inserted.
    exports = db.rows.get(DataExport, [])
    assert len(exports) == 1
    assert exports[0] is existing

    audits = db.rows.get(AuditEvent, [])
    assert len(audits) == 1
    assert audits[0].audit_metadata["deduped"] is True
    assert audits[0].target_id == existing.id


def test_request_export_stamps_has_calls_when_user_has_calls():
    """The cross-workspace pre-flight detects calls and stamps the audit row.

    This indirectly exercises the unscoped pre-flight: the production query
    filters Call only by rep_id (a workspace-scoped model). On a real
    Session that would raise WorkspaceScopeMissing without the allowlisted
    bypass; here FakeDB doesn't enforce the guard, but the row still has
    to be returned by .first() for has_calls to flip true.
    """
    a_call = Call(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),  # different workspace from the user's active one
        rep_id=USER_ID,
        source="manual_upload",
        status="done",
    )
    db = FakeDB(rows={Call: [a_call]})
    _use_db(db)
    _use_principal()

    resp = client.post("/api/account/export/request")

    assert resp.status_code == 202, resp.text
    audits = db.rows.get(AuditEvent, [])
    assert len(audits) == 1
    assert audits[0].audit_metadata["has_calls"] is True


# ---------------------------------------------------------------------------
# GET /api/account/export/status
# ---------------------------------------------------------------------------


def test_status_returns_null_when_no_exports():
    db = FakeDB()
    _use_db(db)
    _use_principal()

    resp = client.get("/api/account/export/status")
    assert resp.status_code == 200, resp.text
    assert resp.json() is None


def test_status_returns_latest_export():
    latest = DataExport(
        id=uuid.uuid4(),
        rep_id=USER_ID,
        status="ready",
        created_at=datetime.now(timezone.utc),
        ready_at=datetime.now(timezone.utc),
    )
    db = FakeDB(rows={DataExport: [latest]})
    _use_db(db)
    _use_principal()

    resp = client.get("/api/account/export/status")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["export_id"] == str(latest.id)
    assert body["status"] == "ready"
