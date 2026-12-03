"""Unit tests for /coaching/* endpoints (NUM-431).

Covers the rubric-template list endpoint plus the workspace settings
read/update path. Uses the same FakeDB / dependency-override pattern as
the auth_v2 suite so no real Postgres or Redis is needed.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.deps import current_principal, get_db
from app.core.principal import Principal
from app.main import app
from app.models.workspace import Workspace

client = TestClient(app)


USER_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
WORKSPACE_ID = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
SESSION_ID = uuid.UUID("dddddddd-dddd-dddd-dddd-dddddddddddd")


class _FakeQuery:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def filter(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def first(self) -> Any | None:
        return self._rows[0] if self._rows else None


class FakeDB:
    def __init__(self, rows: dict[Any, list[Any]] | None = None) -> None:
        self.rows: dict[Any, list[Any]] = rows or {}
        self.committed = False
        self.refreshed: list[Any] = []

    def query(self, model) -> _FakeQuery:
        return _FakeQuery(self.rows.get(model, []))

    def commit(self) -> None:
        self.committed = True

    def refresh(self, obj: Any) -> None:
        self.refreshed.append(obj)

    def close(self) -> None:
        pass


def _principal(role: str = "manager") -> Principal:
    return Principal(
        user_id=USER_ID,
        workspace_id=WORKSPACE_ID,
        role=role,
        session_id=SESSION_ID,
    )


def _workspace(template_id: str = "generic_discovery") -> Workspace:
    return Workspace(
        id=WORKSPACE_ID,
        name="Acme",
        slug="acme",
        default_rubric_template_id=template_id,
    )


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(current_principal, None)


# ---- GET /coaching/rubric-templates -----------------------------------


def test_list_rubric_templates_returns_all_four_starters():
    app.dependency_overrides[get_db] = lambda: FakeDB()
    app.dependency_overrides[current_principal] = lambda: _principal("rep")
    resp = client.get("/coaching/rubric-templates")
    assert resp.status_code == 200
    body = resp.json()
    ids = {t["id"] for t in body}
    assert ids == {
        "saas_outbound",
        "agency_discovery",
        "recruiting_outbound",
        "generic_discovery",
    }
    for tpl in body:
        assert tpl["description"].strip()
        assert tpl["item_count"] >= 5
        assert len(tpl["items"]) == tpl["item_count"]


def test_list_rubric_templates_requires_auth():
    resp = client.get("/coaching/rubric-templates")
    assert resp.status_code == 401


# ---- GET /coaching/settings -------------------------------------------


def test_get_settings_returns_workspace_default():
    db = FakeDB(rows={Workspace: [_workspace("saas_outbound")]})
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[current_principal] = lambda: _principal("rep")
    resp = client.get("/coaching/settings")
    assert resp.status_code == 200
    assert resp.json() == {"default_rubric_template_id": "saas_outbound"}


# ---- PATCH /coaching/settings -----------------------------------------


def test_patch_settings_manager_can_update():
    workspace = _workspace("generic_discovery")
    db = FakeDB(rows={Workspace: [workspace]})
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[current_principal] = lambda: _principal("manager")
    resp = client.patch(
        "/coaching/settings",
        json={"default_rubric_template_id": "agency_discovery"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"default_rubric_template_id": "agency_discovery"}
    assert workspace.default_rubric_template_id == "agency_discovery"
    assert db.committed


def test_patch_settings_rep_is_forbidden():
    db = FakeDB(rows={Workspace: [_workspace()]})
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[current_principal] = lambda: _principal("rep")
    resp = client.patch(
        "/coaching/settings",
        json={"default_rubric_template_id": "saas_outbound"},
    )
    assert resp.status_code == 403


def test_patch_settings_rejects_unknown_template_id():
    db = FakeDB(rows={Workspace: [_workspace()]})
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[current_principal] = lambda: _principal("manager")
    resp = client.patch(
        "/coaching/settings",
        json={"default_rubric_template_id": "made_up_template"},
    )
    assert resp.status_code == 400
    assert "made_up_template" in resp.json()["detail"]
