"""NUM-1364: /integrations/requests demand-capture API tests.

Real-Postgres integration tests (conftest ``db_session``) with auth stubbed
via dependency override. Covers the request round-trip + counts, POST
idempotency, the DELETE un-request toggle, workspace scope isolation
(workspace B never sees A's counts), other_url validation, and the
exactly-one-of-tool_key/other_url rule.
"""

from __future__ import annotations

import uuid

import bcrypt as _bcrypt
import fakeredis
import pytest
from fastapi.testclient import TestClient

from app.api.deps import current_principal
from app.core import rate_limit as rl
from app.core.database import get_db
from app.core.principal import Principal
from app.main import app
from app.models.integration_request import IntegrationRequest
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember

client = TestClient(app)


@pytest.fixture()
def api_db(db_session):
    app.dependency_overrides[get_db] = lambda: db_session
    yield db_session
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture()
def as_principal():
    """Returns a setter that stubs the authenticated caller."""

    def _set(user, workspace, role: str = "member"):
        principal = Principal(
            user_id=user.id,
            workspace_id=workspace.id,
            role=role,
            session_id=uuid.uuid4(),
        )
        app.dependency_overrides[current_principal] = lambda: principal

    yield _set
    app.dependency_overrides.pop(current_principal, None)


@pytest.fixture(autouse=True)
def fake_redis():
    """Fresh fakeredis per test — POST /integrations/requests hits the
    per-user rate-limit bucket on every call."""
    client = fakeredis.FakeRedis(decode_responses=False)
    rl.set_client(client)
    yield client
    rl.set_client(None)


def _seed_user(db, workspace) -> User:
    uid = uuid.uuid4()
    user = User(
        id=uid,
        email=f"member-{uid.hex[:8]}@example.com",
        name="Second Member",
        role="rep",
        password_hash=_bcrypt.hashpw(b"testpass123", _bcrypt.gensalt()).decode(),
        token_version=1,
    )
    db.add(user)
    db.flush()
    db.add(WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="member"))
    db.flush()
    return user


def _seed_workspace(db) -> Workspace:
    uid = uuid.uuid4()
    workspace = Workspace(
        id=uuid.uuid4(),
        name="Other Workspace",
        slug=f"other-{uid.hex[:8]}",
        consent_attested=True,
        consent_copy_version="2026-05-v1",
    )
    db.add(workspace)
    db.flush()
    return workspace


def test_request_roundtrip_and_count(api_db, auth_seed, as_principal):
    workspace, user, _ = auth_seed
    as_principal(user, workspace)

    res = client.post("/integrations/requests", json={"tool_key": "slack"})
    assert res.status_code == 201
    assert res.json() == {"tool_key": "slack", "count": 1, "requested_by_me": True}

    res = client.get("/integrations/requests")
    assert res.status_code == 200
    body = res.json()
    assert body["requests"] == [
        {"tool_key": "slack", "count": 1, "requested_by_me": True}
    ]
    assert body["other_count"] == 0


def test_repeat_post_is_idempotent(api_db, auth_seed, as_principal):
    workspace, user, _ = auth_seed
    as_principal(user, workspace)

    first = client.post("/integrations/requests", json={"tool_key": "notion"})
    second = client.post("/integrations/requests", json={"tool_key": "notion"})
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["count"] == 1


def test_second_member_sees_count_but_not_requested_by_me(
    api_db, auth_seed, as_principal
):
    workspace, user, _ = auth_seed
    other_member = _seed_user(api_db, workspace)

    as_principal(user, workspace)
    assert (
        client.post("/integrations/requests", json={"tool_key": "hubspot"}).status_code
        == 201
    )

    as_principal(other_member, workspace)
    body = client.get("/integrations/requests").json()
    assert body["requests"] == [
        {"tool_key": "hubspot", "count": 1, "requested_by_me": False}
    ]

    # Their own request bumps the count to 2 for everyone in the workspace.
    assert (
        client.post("/integrations/requests", json={"tool_key": "hubspot"}).json()[
            "count"
        ]
        == 2
    )


def test_scope_isolation_between_workspaces(api_db, auth_seed, as_principal):
    workspace_a, user_a, _ = auth_seed
    workspace_b = _seed_workspace(api_db)
    user_b = _seed_user(api_db, workspace_b)

    as_principal(user_a, workspace_a)
    assert (
        client.post(
            "/integrations/requests", json={"tool_key": "salesforce"}
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/integrations/requests", json={"other_url": "https://example.com/tool"}
        ).status_code
        == 201
    )

    as_principal(user_b, workspace_b)
    body = client.get("/integrations/requests").json()
    assert body["requests"] == []
    assert body["other_count"] == 0


def test_delete_unrequest_toggles(api_db, auth_seed, as_principal):
    workspace, user, _ = auth_seed
    as_principal(user, workspace)

    client.post("/integrations/requests", json={"tool_key": "outline"})
    res = client.delete("/integrations/requests/outline")
    assert res.status_code == 204

    body = client.get("/integrations/requests").json()
    assert body["requests"] == []

    # Deleting an absent request is an idempotent no-op.
    assert client.delete("/integrations/requests/outline").status_code == 204


def test_other_url_stored_raw_and_not_echoed(api_db, auth_seed, as_principal):
    workspace, user, _ = auth_seed
    as_principal(user, workspace)

    url = 'https://example.com/tool?q="><script>alert(1)</script>'
    res = client.post("/integrations/requests", json={"other_url": url})
    assert res.status_code == 201
    assert res.json() == {"recorded": True}

    row = (
        api_db.query(IntegrationRequest)
        .filter(
            IntegrationRequest.workspace_id == workspace.id,
            IntegrationRequest.other_url.isnot(None),
        )
        .one()
    )
    assert row.other_url == url  # stored raw, escaping is the renderer's job

    body = client.get("/integrations/requests").json()
    assert body["other_count"] == 1
    assert url not in str(body)  # raw URLs never leave the DB via the list API


@pytest.mark.parametrize(
    "bad_url",
    [
        "ftp://example.com/tool",
        "javascript:alert(1)",
        "not-a-url",
        "https://",
        "https://example.com/" + "a" * 2048,
    ],
)
def test_other_url_validation_rejects(api_db, auth_seed, as_principal, bad_url):
    workspace, user, _ = auth_seed
    as_principal(user, workspace)
    res = client.post("/integrations/requests", json={"other_url": bad_url})
    assert res.status_code == 422


def test_unknown_tool_key_rejected(api_db, auth_seed, as_principal):
    workspace, user, _ = auth_seed
    as_principal(user, workspace)
    res = client.post("/integrations/requests", json={"tool_key": "winamp"})
    assert res.status_code == 422


def test_exactly_one_of_tool_key_or_other_url(api_db, auth_seed, as_principal):
    workspace, user, _ = auth_seed
    as_principal(user, workspace)

    both = client.post(
        "/integrations/requests",
        json={"tool_key": "slack", "other_url": "https://example.com"},
    )
    neither = client.post("/integrations/requests", json={})
    assert both.status_code == 422
    assert neither.status_code == 422


def test_rate_limit_21st_post_returns_429(api_db, auth_seed, as_principal):
    workspace, user, _ = auth_seed
    as_principal(user, workspace)

    for i in range(20):
        res = client.post(
            "/integrations/requests",
            json={"other_url": f"https://example.com/tool-{i}"},
        )
        assert res.status_code == 201, f"post {i} unexpectedly limited"

    res = client.post(
        "/integrations/requests", json={"other_url": "https://example.com/tool-21"}
    )
    assert res.status_code == 429
    assert int(res.headers["Retry-After"]) >= 1

    # Second member is a separate bucket — not affected.
    second = _seed_user(api_db, workspace)
    as_principal(second, workspace)
    res = client.post("/integrations/requests", json={"tool_key": "slack"})
    assert res.status_code == 201
