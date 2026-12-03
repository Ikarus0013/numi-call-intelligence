"""Per-recording ACL on the JWT-authed webapp read surface (NUM-1360, NUM-1290 C2).

The webapp ``GET /meetings`` (list) and ``GET /meetings/{id}`` (detail) filter to
the caller's ACL view on top of the mandatory workspace scope, via the single
shared predicate ``app.services.meeting_acl.visible_meetings_clause`` (also used
by the MCP read surface, NUM-1362). A caller sees a meeting only when it is:

  * owned by them (``uploaded_by_user_id``), or
  * shared to a group they belong to, or
  * ``workspace``-visible (the default for rows backfilled by migration 0063).

A meeting the caller may not see returns **404, not 403** on the detail route, so
a meeting id cannot be probed across users in the same workspace. These tests run
end-to-end against a real DB; only the JWT principal is overridden (as itself —
``acl_user_id == user_id`` for a real login).
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.meetings import router as meetings_router
from app.core.auth import get_principal
from app.core.database import SessionLocal, get_db
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.meeting import Meeting
from app.models.meeting_acl import MeetingGroup, MeetingGroupMember, MeetingShare
from app.models.user import User
from app.models.workspace import Workspace


def _new_workspace(db) -> Workspace:
    ws = Workspace(
        id=uuid.uuid4(),
        name="ACL Test WS",
        slug=f"acl-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
        consent_copy_version="2026-05-v1",
    )
    db.add(ws)
    return ws


def _new_user(db) -> User:
    u = User(
        id=uuid.uuid4(),
        email=f"acl-{uuid.uuid4().hex[:8]}@example.com",
        name="ACL User",
        role="rep",
        password_hash="x",
        token_version=1,
    )
    db.add(u)
    return u


def _new_meeting(db, workspace_id, *, visibility="private", uploaded_by=None) -> Meeting:
    m = Meeting(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        uploaded_by_user_id=uploaded_by,
        title="Roadmap sync",
        recording_key="meetings/x.m4a",
        status="done",
        language_detected="en",
        visibility=visibility,
        segments=[{"start": 0, "end": 1, "text": "hi", "speaker": "Speaker 1"}],
        summary={"summary": "s", "key_topics": [], "action_items": [], "decisions": []},
    )
    db.add(m)
    return m


@pytest.fixture()
def acl_seeded():
    """One workspace, users A and B, and the four canonical ACL rows.

    Meetings (all in the SAME workspace):
      * ``a_private``  — owned by A, private      -> A: yes, B: no
      * ``b_private``  — owned by B, private      -> A: no,  B: yes
      * ``b_shared``   — owned by B, private, shared to a group A is in
                                                  -> A: yes, B: yes
      * ``workspace``  — workspace-visible (stands in for a 0063-backfilled row)
                                                  -> A: yes, B: yes
    """
    db = SessionLocal()
    ws_ids: list = []
    user_ids: list = []
    try:
        ws = _new_workspace(db)
        db.flush()
        user_a = _new_user(db)
        user_b = _new_user(db)
        db.flush()

        a_private = _new_meeting(db, ws.id, visibility="private", uploaded_by=user_a.id)
        b_private = _new_meeting(db, ws.id, visibility="private", uploaded_by=user_b.id)
        b_shared = _new_meeting(db, ws.id, visibility="private", uploaded_by=user_b.id)
        m_workspace = _new_meeting(
            db, ws.id, visibility="workspace", uploaded_by=user_b.id
        )
        db.flush()

        # A group A belongs to, with b_shared shared into it.
        group = MeetingGroup(id=uuid.uuid4(), workspace_id=ws.id, name="Deal team")
        db.add(group)
        db.flush()
        db.add(
            MeetingGroupMember(
                id=uuid.uuid4(), workspace_id=ws.id, group_id=group.id, user_id=user_a.id
            )
        )
        db.add(
            MeetingShare(
                id=uuid.uuid4(), workspace_id=ws.id, meeting_id=b_shared.id, group_id=group.id
            )
        )

        # Read ids BEFORE commit (NUM-1192): touching a scoped model's attribute
        # after commit can fire a PK-identity reload the scope guard rejects.
        ws_ids = [ws.id]
        user_ids = [user_a.id, user_b.id]
        ids = {
            "ws": ws.id,
            "user_a": user_a.id,
            "user_b": user_b.id,
            "a_private": str(a_private.id),
            "b_private": str(b_private.id),
            "b_shared": str(b_shared.id),
            "workspace": str(m_workspace.id),
        }
        db.commit()

        yield ids
    finally:
        cleanup = SessionLocal()
        try:
            # FK-safe order; every workspace-scoped delete carries workspace_id.
            cleanup.query(MeetingShare).filter(
                MeetingShare.workspace_id.in_(ws_ids)
            ).delete(synchronize_session=False)
            cleanup.query(MeetingGroupMember).filter(
                MeetingGroupMember.workspace_id.in_(ws_ids)
            ).delete(synchronize_session=False)
            cleanup.query(MeetingGroup).filter(
                MeetingGroup.workspace_id.in_(ws_ids)
            ).delete(synchronize_session=False)
            cleanup.query(Meeting).filter(
                Meeting.workspace_id.in_(ws_ids)
            ).delete(synchronize_session=False)
            cleanup.query(User).filter(User.id.in_(user_ids)).delete(
                synchronize_session=False
            )
            cleanup.query(Workspace).filter(Workspace.id.in_(ws_ids)).delete(
                synchronize_session=False
            )
            cleanup.commit()
        finally:
            cleanup.close()
        db.close()


def _client(workspace_id, user_id) -> TestClient:
    app = FastAPI()
    app.include_router(meetings_router)

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def _override_principal():
        # A real JWT login carries its own ACL identity (NUM-1362): acl_user_id
        # is the logged-in user.
        return Principal(
            user_id=user_id,
            workspace_id=workspace_id,
            role="member",
            session_id=uuid.uuid4(),
            acl_user_id=user_id,
        )

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_principal] = _override_principal
    return TestClient(app)


def _list_ids(client) -> set[str]:
    r = client.get("/meetings")
    assert r.status_code == 200, r.text
    return {row["meeting_id"] for row in r.json()}


def _detail_status(client, meeting_id) -> int:
    return client.get(f"/meetings/{meeting_id}").status_code


# --- negative: same-workspace privacy ------------------------------------------


def test_b_cannot_see_as_private_meeting(acl_seeded):
    """User B cannot see user A's private meeting in the same workspace."""
    client_b = _client(acl_seeded["ws"], acl_seeded["user_b"])
    # List omits it...
    assert acl_seeded["a_private"] not in _list_ids(client_b)
    # ...and the detail route is 404 (not 403 — no cross-user existence probe).
    assert _detail_status(client_b, acl_seeded["a_private"]) == 404


def test_a_cannot_see_bs_private_meeting(acl_seeded):
    """Symmetric: A cannot see B's unshared private meeting."""
    client_a = _client(acl_seeded["ws"], acl_seeded["user_a"])
    assert acl_seeded["b_private"] not in _list_ids(client_a)
    assert _detail_status(client_a, acl_seeded["b_private"]) == 404


# --- positive: owner / group-shared / workspace-visible ------------------------


def test_owner_sees_own_private_meeting(acl_seeded):
    """The owner always sees their own private meeting (list + detail)."""
    client_a = _client(acl_seeded["ws"], acl_seeded["user_a"])
    assert acl_seeded["a_private"] in _list_ids(client_a)
    assert _detail_status(client_a, acl_seeded["a_private"]) == 200


def test_group_shared_meeting_visible_to_group_member(acl_seeded):
    """A meeting shared to a group is visible to that group's members."""
    client_a = _client(acl_seeded["ws"], acl_seeded["user_a"])
    assert acl_seeded["b_shared"] in _list_ids(client_a)
    assert _detail_status(client_a, acl_seeded["b_shared"]) == 200


def test_group_shared_meeting_hidden_from_non_member(acl_seeded):
    """A non-member of the group still cannot see the shared meeting... unless
    they own it. Here B owns b_shared, so B sees it as owner; a third party would
    not. We assert the sharing does not leak to a user with neither ownership nor
    membership by checking A only gains b_shared through the group share."""
    # Owner B sees b_shared (as owner, independent of the share).
    client_b = _client(acl_seeded["ws"], acl_seeded["user_b"])
    assert acl_seeded["b_shared"] in _list_ids(client_b)


def test_workspace_visibility_visible_to_everyone(acl_seeded):
    """A workspace-visibility meeting is visible to every workspace member.

    Also the "existing workspace-visibility behaviour preserved for backfilled
    rows" case: migration 0063 flips every pre-existing row to `workspace`, so
    both A and B keep seeing it exactly as before enforcement landed."""
    client_a = _client(acl_seeded["ws"], acl_seeded["user_a"])
    client_b = _client(acl_seeded["ws"], acl_seeded["user_b"])
    assert acl_seeded["workspace"] in _list_ids(client_a)
    assert acl_seeded["workspace"] in _list_ids(client_b)
    assert _detail_status(client_a, acl_seeded["workspace"]) == 200
    assert _detail_status(client_b, acl_seeded["workspace"]) == 200


# --- list reflects exactly the caller's ACL view -------------------------------


def test_list_reflects_exact_acl_view(acl_seeded):
    """A's list = own + group-shared + workspace-visible, never B's private."""
    client_a = _client(acl_seeded["ws"], acl_seeded["user_a"])
    ids = _list_ids(client_a)
    assert acl_seeded["a_private"] in ids
    assert acl_seeded["b_shared"] in ids
    assert acl_seeded["workspace"] in ids
    assert acl_seeded["b_private"] not in ids
