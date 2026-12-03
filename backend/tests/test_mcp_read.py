"""Tests for the read-only MCP + API meeting surface (NUM-1066).

Exercises the `/mcp/v1` router end-to-end against a real DB: token auth,
workspace isolation, revocation, and the transcript/summary shapes. The
token-auth dependency (``mcp_principal``) and every route are read-only, so
these tests only ever read seeded rows.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.mcp_read import router as mcp_read_router
from app.core.api_token import display_prefix, generate_token, hash_token
from app.core.database import SessionLocal, get_db
from app.models.meeting import Meeting
from app.models.meeting_acl import MeetingGroup, MeetingGroupMember, MeetingShare
from app.models.meeting_api_token import MeetingApiToken
from app.models.user import User
from app.models.workspace import Workspace

_SEGMENTS = [
    {"start": 0.0, "end": 3.2, "speaker": "Speaker 1", "text": "Welcome everyone."},
    {"start": 3.2, "end": 7.0, "speaker": "Speaker 2", "text": "Let's ship Friday."},
]
_SUMMARY = {
    "summary": "The team agreed to ship the release on Friday.",
    "key_topics": ["release timing"],
    "action_items": [
        {"text": "Cut the build", "owner": "Speaker 1", "verbatim_quote": "ship Friday"}
    ],
    "decisions": [{"text": "Ship Friday", "verbatim_quote": "ship Friday"}],
    "dropped_ungrounded": {"action_items": [], "decisions": []},
}


def _make_app() -> FastAPI:
    app = FastAPI()
    app.include_router(mcp_read_router)

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    return app


def _new_workspace(db) -> Workspace:
    ws = Workspace(
        id=uuid.uuid4(),
        name="MCP Test WS",
        slug=f"mcp-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
        consent_copy_version="2026-05-v1",
    )
    db.add(ws)
    return ws


def _new_meeting(
    db,
    workspace_id,
    *,
    with_summary=True,
    visibility="workspace",
    uploaded_by=None,
) -> Meeting:
    # Default visibility="workspace": these are pre-existing rows (the 0057
    # backfill made every meeting that predates the ACL workspace-visible), so a
    # legacy token with no creator can still read them. ACL-specific tests pass
    # visibility="private" + uploaded_by explicitly.
    m = Meeting(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        uploaded_by_user_id=uploaded_by,
        title="Weekly sync",
        status="done",
        language_detected="en",
        visibility=visibility,
        segments=_SEGMENTS,
        summary=_SUMMARY if with_summary else None,
    )
    db.add(m)
    return m


def _new_user(db, *, email=None) -> User:
    user = User(
        id=uuid.uuid4(),
        email=email or f"mcp-{uuid.uuid4().hex[:8]}@example.com",
        name="MCP User",
        role="rep",
        password_hash="x",
        token_version=1,
    )
    db.add(user)
    return user


def _mint(db, workspace_id, *, revoked=False, created_by=None) -> str:
    token = generate_token()
    row = MeetingApiToken(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        name="test",
        token_prefix=display_prefix(token),
        token_hash=hash_token(token),
        created_by_user_id=created_by,
    )
    if revoked:
        from datetime import datetime, timezone

        row.revoked_at = datetime.now(timezone.utc)
    db.add(row)
    return token


@pytest.fixture()
def seeded():
    """Two workspaces (A with a meeting + tokens, B with its own meeting)."""
    db = SessionLocal()
    created = {"workspaces": [], "meetings": [], "tokens": []}
    try:
        ws_a = _new_workspace(db)
        ws_b = _new_workspace(db)
        db.flush()
        m_a = _new_meeting(db, ws_a.id)
        m_b = _new_meeting(db, ws_b.id)
        db.flush()
        token_a = _mint(db, ws_a.id)
        token_revoked = _mint(db, ws_a.id, revoked=True)

        # NUM-1192: read the ids BEFORE commit. `SessionLocal` leaves
        # expire_on_commit on, so touching `m_a.id` afterwards fires a
        # PK-identity reload of `meetings` with no workspace filter, which the
        # NUM-396 scope guard rejects. That made this suite pass in isolation
        # and ERROR in any run where another module had already imported the
        # guard — i.e. the MCP isolation tests never ran in a full suite.
        created["workspaces"] = [ws_a.id, ws_b.id]
        created["meetings"] = [m_a.id, m_b.id]
        ids = {
            "ws_a": ws_a.id,
            "ws_b": ws_b.id,
            "meeting_a": str(m_a.id),
            "meeting_b": str(m_b.id),
        }
        db.commit()

        yield {
            **ids,
            "token_a": token_a,
            "token_revoked": token_revoked,
        }
    finally:
        # Explicit teardown: these rows were committed on a real DB.
        cleanup = SessionLocal()
        try:
            cleanup.query(MeetingApiToken).filter(
                MeetingApiToken.workspace_id.in_(created["workspaces"])
            ).delete(synchronize_session=False)
            # NUM-1192: filter by workspace_id, not id. `meetings` is a
            # workspace-scoped table, so an id-only DELETE trips the NUM-396
            # scope guard — but only once some earlier test module has imported
            # the guard, which made this whole suite pass alone and ERROR in a
            # full run. The MCP isolation guarantees were never actually
            # exercised in CI as a result.
            cleanup.query(Meeting).filter(
                Meeting.workspace_id.in_(created["workspaces"]),
                Meeting.id.in_(created["meetings"]),
            ).delete(synchronize_session=False)
            cleanup.query(Workspace).filter(
                Workspace.id.in_(created["workspaces"])
            ).delete(synchronize_session=False)
            cleanup.commit()
        finally:
            cleanup.close()
        db.close()


@pytest.fixture()
def client():
    return TestClient(_make_app())


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_list_meetings_returns_own_workspace(client, seeded):
    r = client.get("/mcp/v1/meetings", headers=_auth(seeded["token_a"]))
    assert r.status_code == 200
    ids = {row["meeting_id"] for row in r.json()}
    assert seeded["meeting_a"] in ids
    assert seeded["meeting_b"] not in ids  # workspace isolation


def test_summary_shape(client, seeded):
    r = client.get(
        f"/mcp/v1/meetings/{seeded['meeting_a']}/summary",
        headers=_auth(seeded["token_a"]),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["summary"].startswith("The team agreed")
    assert body["action_items"][0]["owner"] == "Speaker 1"
    assert body["decisions"][0]["text"] == "Ship Friday"


def test_transcript_shape(client, seeded):
    r = client.get(
        f"/mcp/v1/meetings/{seeded['meeting_a']}/transcript",
        headers=_auth(seeded["token_a"]),
    )
    assert r.status_code == 200
    segs = r.json()["segments"]
    assert len(segs) == 2
    assert segs[0]["speaker"] == "Speaker 1"


def test_cross_workspace_meeting_is_404(client, seeded):
    # Token for workspace A must not read workspace B's meeting.
    r = client.get(
        f"/mcp/v1/meetings/{seeded['meeting_b']}/summary",
        headers=_auth(seeded["token_a"]),
    )
    assert r.status_code == 404


def test_missing_token_is_401(client, seeded):
    r = client.get("/mcp/v1/meetings")
    assert r.status_code == 401


def test_non_api_token_is_401(client, seeded):
    # A JWT-shaped credential (no numi_ro_ prefix) is rejected here.
    r = client.get("/mcp/v1/meetings", headers=_auth("eyJhbGciOiJIUzI1NiJ9.abc.def"))
    assert r.status_code == 401


def test_unknown_token_is_401(client, seeded):
    r = client.get("/mcp/v1/meetings", headers=_auth(generate_token()))
    assert r.status_code == 401


def test_revoked_token_is_401(client, seeded):
    r = client.get("/mcp/v1/meetings", headers=_auth(seeded["token_revoked"]))
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# NUM-1362 (NUM-1290 C4): per-recording ACL on the read surface.
#
# A numi_ro_ token reads the ACL view of its *creator* (owner + group-shared +
# workspace-visible). A private meeting owned by someone else is invisible
# (404, never 403 — the token can't probe its existence). A legacy token with
# no recorded creator fails closed to workspace-visible meetings only.
# ---------------------------------------------------------------------------


@pytest.fixture()
def acl_seeded():
    """One workspace; users A and B; a token created by A and a legacy token.

    Meetings in the workspace:
      * ``b_private`` — owned by B, private             -> A: no,  legacy: no
      * ``b_shared``  — owned by B, private, shared to a
                        group A belongs to               -> A: yes, legacy: no
      * ``workspace`` — owned by B, workspace-visible    -> A: yes, legacy: yes
      * ``a_own``     — owned by A, private              -> A: yes, legacy: no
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

        b_private = _new_meeting(db, ws.id, visibility="private", uploaded_by=user_b.id)
        b_shared = _new_meeting(db, ws.id, visibility="private", uploaded_by=user_b.id)
        m_workspace = _new_meeting(db, ws.id, visibility="workspace", uploaded_by=user_b.id)
        a_own = _new_meeting(db, ws.id, visibility="private", uploaded_by=user_a.id)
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

        token_a = _mint(db, ws.id, created_by=user_a.id)
        token_legacy = _mint(db, ws.id, created_by=None)

        # Read ids BEFORE commit (NUM-1192): touching a scoped model's attribute
        # after commit can fire a PK-identity reload the scope guard rejects.
        ws_ids = [ws.id]
        user_ids = [user_a.id, user_b.id]
        ids = {
            "ws": ws.id,
            "b_private": str(b_private.id),
            "b_shared": str(b_shared.id),
            "workspace": str(m_workspace.id),
            "a_own": str(a_own.id),
        }
        db.commit()

        yield {**ids, "token_a": token_a, "token_legacy": token_legacy}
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
            cleanup.query(MeetingApiToken).filter(
                MeetingApiToken.workspace_id.in_(ws_ids)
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


def _summary_status(client, meeting_id, token) -> int:
    return client.get(
        f"/mcp/v1/meetings/{meeting_id}/summary", headers=_auth(token)
    ).status_code


def test_acl_other_users_private_meeting_is_404(client, acl_seeded):
    """A's token must not read B's private meeting — on any of the routes."""
    token = acl_seeded["token_a"]
    mid = acl_seeded["b_private"]
    assert _summary_status(client, mid, token) == 404
    assert client.get(
        f"/mcp/v1/meetings/{mid}", headers=_auth(token)
    ).status_code == 404
    assert client.get(
        f"/mcp/v1/meetings/{mid}/transcript", headers=_auth(token)
    ).status_code == 404


def test_acl_group_shared_meeting_is_visible(client, acl_seeded):
    """A's token reads B's private meeting once it's shared to a group A is in."""
    assert (
        _summary_status(client, acl_seeded["b_shared"], acl_seeded["token_a"]) == 200
    )


def test_acl_workspace_meeting_is_visible(client, acl_seeded):
    """A workspace-visible meeting is readable by A's token."""
    assert (
        _summary_status(client, acl_seeded["workspace"], acl_seeded["token_a"]) == 200
    )


def test_acl_own_private_meeting_is_visible(client, acl_seeded):
    """A's token reads A's own private meeting."""
    assert _summary_status(client, acl_seeded["a_own"], acl_seeded["token_a"]) == 200


def test_acl_list_reflects_creator_view(client, acl_seeded):
    """The list shows exactly A's ACL view: shared + workspace + own, never B's private."""
    r = client.get("/mcp/v1/meetings", headers=_auth(acl_seeded["token_a"]))
    assert r.status_code == 200
    ids = {row["meeting_id"] for row in r.json()}
    assert acl_seeded["b_shared"] in ids
    assert acl_seeded["workspace"] in ids
    assert acl_seeded["a_own"] in ids
    assert acl_seeded["b_private"] not in ids


def test_acl_legacy_token_sees_workspace_only(client, acl_seeded):
    """A legacy token (null creator) fails closed to workspace-visible meetings."""
    token = acl_seeded["token_legacy"]

    # List: only the workspace-visible meeting.
    r = client.get("/mcp/v1/meetings", headers=_auth(token))
    assert r.status_code == 200
    ids = {row["meeting_id"] for row in r.json()}
    assert ids == {acl_seeded["workspace"]}

    # Direct reads: workspace-visible yes; private/shared/own no.
    assert _summary_status(client, acl_seeded["workspace"], token) == 200
    assert _summary_status(client, acl_seeded["b_private"], token) == 404
    assert _summary_status(client, acl_seeded["b_shared"], token) == 404
    assert _summary_status(client, acl_seeded["a_own"], token) == 404
