"""Groups + sharing + owner visibility controls (NUM-1361, NUM-1290 C3).

Exercises the mutation surface (``app.api.meeting_sharing``) end-to-end against a
real DB, and asserts the resulting access changes through the ACL-enforced read
surface (``GET /meetings`` / ``GET /meetings/{id}``, NUM-1360) so a "gained
visibility" claim is proven by an actual read, not just a row in a table.

Done-when coverage (from the ticket):
  * non-owner cannot share (403)                              -> test_non_owner_cannot_share
  * share -> group members gain visibility                    -> test_share_grants_group_member_visibility
  * unshare -> revoked                                        -> test_unshare_revokes_visibility
  * set visibility=workspace -> everyone sees                 -> test_set_visibility_workspace_everyone_sees
  * a manager cannot read another user's still-private meeting -> test_manager_cannot_read_private_meeting

Plus the load-bearing confidentiality guard the ticket's model depends on:
  * a non-creator, non-manager member cannot add themselves to a group
    (else sharing to a group would be defeated by self-joining) ->
    test_member_cannot_self_add_to_group
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.meeting_sharing import router as sharing_router
from app.api.meetings import router as meetings_router
from app.core.auth import get_principal
from app.core.database import SessionLocal, get_db
from app.core.principal import Principal
from app.models.audit_event import AuditEvent
from app.models.meeting import Meeting
from app.models.meeting_acl import MeetingGroup, MeetingGroupMember, MeetingShare
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember


def _new_workspace(db) -> Workspace:
    ws = Workspace(
        id=uuid.uuid4(),
        name="Sharing Test WS",
        slug=f"share-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
        consent_copy_version="2026-05-v1",
    )
    db.add(ws)
    return ws


def _new_user(db, role="rep") -> User:
    u = User(
        id=uuid.uuid4(),
        email=f"share-{uuid.uuid4().hex[:8]}@example.com",
        name="Share User",
        role=role,
        password_hash="x",
        token_version=1,
    )
    db.add(u)
    return u


def _add_member(db, workspace_id, user_id, role):
    db.add(WorkspaceMember(workspace_id=workspace_id, user_id=user_id, role=role))


def _new_meeting(db, workspace_id, *, uploaded_by, visibility="private") -> Meeting:
    m = Meeting(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        uploaded_by_user_id=uploaded_by,
        title="Confidential sync",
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
def seeded():
    """One workspace; owner A, member B, manager M; A's private meeting.

    Roles are workspace-membership roles: A/B are reps, M is a manager.
    """
    db = SessionLocal()
    ws_ids: list = []
    try:
        ws = _new_workspace(db)
        db.flush()
        user_a = _new_user(db)  # owner
        user_b = _new_user(db)  # ordinary member
        user_m = _new_user(db, role="manager")  # workspace manager
        db.flush()
        _add_member(db, ws.id, user_a.id, "rep")
        _add_member(db, ws.id, user_b.id, "rep")
        _add_member(db, ws.id, user_m.id, "manager")

        a_private = _new_meeting(db, ws.id, uploaded_by=user_a.id, visibility="private")
        db.flush()

        ws_ids = [ws.id]
        ids = {
            "ws": ws.id,
            "a": user_a.id,
            "b": user_b.id,
            "m": user_m.id,
            "a_private": str(a_private.id),
        }
        db.commit()
        yield ids
    finally:
        # Best-effort teardown. audit_events is append-only (DELETE blocked by a
        # trigger, even via cascade) and FK-pins workspace + users, so those rows
        # deliberately survive — the throwaway test DB keys everything on unique
        # ids, so a leaked workspace never collides. We only purge the ACL/meeting
        # rows this test owns.
        cleanup = SessionLocal()
        try:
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
            cleanup.commit()
        except Exception:
            cleanup.rollback()
        finally:
            cleanup.close()
        db.close()


def _client(workspace_id, user_id, role="rep") -> TestClient:
    """Both the read surface (ACL-enforced) and the mutation surface, with the
    principal fixed to (user_id, role). A real JWT login carries acl_user_id ==
    user_id."""
    app = FastAPI()
    app.include_router(meetings_router)
    app.include_router(sharing_router)

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def _override_principal():
        return Principal(
            user_id=user_id,
            workspace_id=workspace_id,
            role=role,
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


def _make_group_with(client, name, member_id) -> str:
    """Create a group and add ``member_id`` to it; returns the group id."""
    r = client.post("/meeting-groups", json={"name": name})
    assert r.status_code == 201, r.text
    gid = r.json()["id"]
    r = client.post(f"/meeting-groups/{gid}/members", json={"user_id": str(member_id)})
    assert r.status_code == 201, r.text
    return gid


# --- done-when: owner-only guard ------------------------------------------------


def test_non_owner_cannot_share(seeded):
    """A member who is not the meeting's uploader gets 403 sharing it."""
    owner = _client(seeded["ws"], seeded["a"])
    non_owner = _client(seeded["ws"], seeded["b"])
    # Owner makes a group; non-owner tries to share the owner's meeting to it.
    gid = _make_group_with(owner, "Deal team", seeded["b"])
    r = non_owner.post(
        f"/meetings/{seeded['a_private']}/shares", json={"group_id": gid}
    )
    assert r.status_code == 403, r.text
    # And nothing was shared.
    assert owner.get(f"/meetings/{seeded['a_private']}/shares").json() == []


def test_non_owner_cannot_set_visibility(seeded):
    """set-visibility is owner-only too (403 for a non-owner)."""
    non_owner = _client(seeded["ws"], seeded["b"])
    r = non_owner.put(
        f"/meetings/{seeded['a_private']}/visibility", json={"visibility": "workspace"}
    )
    assert r.status_code == 403, r.text


# --- done-when: share -> visible, unshare -> revoked ---------------------------


def test_share_grants_group_member_visibility(seeded):
    """B cannot see A's private meeting; after A shares it to a group B is in, B can."""
    owner = _client(seeded["ws"], seeded["a"])
    member_b = _client(seeded["ws"], seeded["b"])

    # Baseline: B cannot see A's private meeting.
    assert seeded["a_private"] not in _list_ids(member_b)
    assert member_b.get(f"/meetings/{seeded['a_private']}").status_code == 404

    gid = _make_group_with(owner, "Deal team", seeded["b"])
    r = owner.post(f"/meetings/{seeded['a_private']}/shares", json={"group_id": gid})
    assert r.status_code == 201, r.text

    # B now sees it in the list AND can open it.
    assert seeded["a_private"] in _list_ids(member_b)
    assert member_b.get(f"/meetings/{seeded['a_private']}").status_code == 200

    # The share was audited.
    audit_db = SessionLocal()
    try:
        ev = (
            audit_db.query(AuditEvent)
            .filter(
                AuditEvent.workspace_id == seeded["ws"],
                AuditEvent.target_id == uuid.UUID(seeded["a_private"]),
            )
            .all()
        )
        assert any(e.audit_metadata.get("op") == "share" for e in ev)
    finally:
        audit_db.close()


def test_unshare_revokes_visibility(seeded):
    """After A unshares, B loses visibility again."""
    owner = _client(seeded["ws"], seeded["a"])
    member_b = _client(seeded["ws"], seeded["b"])

    gid = _make_group_with(owner, "Deal team", seeded["b"])
    owner.post(f"/meetings/{seeded['a_private']}/shares", json={"group_id": gid})
    assert seeded["a_private"] in _list_ids(member_b)  # sanity

    r = owner.delete(f"/meetings/{seeded['a_private']}/shares/{gid}")
    assert r.status_code == 204, r.text

    assert seeded["a_private"] not in _list_ids(member_b)
    assert member_b.get(f"/meetings/{seeded['a_private']}").status_code == 404

    # The unshare was audited.
    audit_db = SessionLocal()
    try:
        ev = (
            audit_db.query(AuditEvent)
            .filter(
                AuditEvent.workspace_id == seeded["ws"],
                AuditEvent.target_id == uuid.UUID(seeded["a_private"]),
            )
            .all()
        )
        assert any(e.audit_metadata.get("op") == "unshare" for e in ev)
    finally:
        audit_db.close()


# --- done-when: visibility=workspace -> everyone sees --------------------------


def test_set_visibility_workspace_everyone_sees(seeded):
    """Flipping to workspace visibility makes the meeting visible to every member."""
    owner = _client(seeded["ws"], seeded["a"])
    member_b = _client(seeded["ws"], seeded["b"])

    assert seeded["a_private"] not in _list_ids(member_b)  # baseline

    r = owner.put(
        f"/meetings/{seeded['a_private']}/visibility", json={"visibility": "workspace"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["visibility"] == "workspace"

    assert seeded["a_private"] in _list_ids(member_b)
    assert member_b.get(f"/meetings/{seeded['a_private']}").status_code == 200

    # Owner can flip it back to private and B loses access again.
    owner.put(
        f"/meetings/{seeded['a_private']}/visibility", json={"visibility": "private"}
    )
    assert seeded["a_private"] not in _list_ids(member_b)


def test_set_visibility_rejects_bad_value(seeded):
    owner = _client(seeded["ws"], seeded["a"])
    r = owner.put(
        f"/meetings/{seeded['a_private']}/visibility", json={"visibility": "public"}
    )
    assert r.status_code == 422, r.text


# --- done-when: no manager god-view --------------------------------------------


def test_manager_cannot_read_private_meeting(seeded):
    """A workspace manager still cannot read another user's still-private meeting."""
    manager = _client(seeded["ws"], seeded["m"], role="manager")
    assert seeded["a_private"] not in _list_ids(manager)
    assert manager.get(f"/meetings/{seeded['a_private']}").status_code == 404


# --- confidentiality guard: membership is not self-serve -----------------------


def test_member_cannot_self_add_to_group(seeded):
    """A non-creator, non-manager member cannot add themselves to a group.

    This is what makes sharing-to-a-group confidential: if B could self-join the
    group A shared a meeting to, B would defeat the owner's access choice."""
    owner = _client(seeded["ws"], seeded["a"])
    member_b = _client(seeded["ws"], seeded["b"])

    r = owner.post("/meeting-groups", json={"name": "Deal team"})
    gid = r.json()["id"]
    owner.post(f"/meetings/{seeded['a_private']}/shares", json={"group_id": gid})

    # B is NOT in the group, so B cannot see the shared meeting...
    assert seeded["a_private"] not in _list_ids(member_b)
    # ...and B cannot add themselves to it.
    r = member_b.post(f"/meeting-groups/{gid}/members", json={"user_id": str(seeded["b"])})
    assert r.status_code == 403, r.text
    # Still invisible to B.
    assert seeded["a_private"] not in _list_ids(member_b)


def test_manager_can_manage_any_group(seeded):
    """A workspace manager may manage a group they did not create (ops fallback)."""
    owner = _client(seeded["ws"], seeded["a"])
    manager = _client(seeded["ws"], seeded["m"], role="manager")
    gid = owner.post("/meeting-groups", json={"name": "Deal team"}).json()["id"]
    # Manager renames + adds a member to someone else's group.
    assert manager.patch(f"/meeting-groups/{gid}", json={"name": "Renamed"}).status_code == 200
    r = manager.post(f"/meeting-groups/{gid}/members", json={"user_id": str(seeded["b"])})
    assert r.status_code == 201, r.text


# --- group CRUD basics ---------------------------------------------------------


def test_group_crud_roundtrip(seeded):
    owner = _client(seeded["ws"], seeded["a"])
    # create
    gid = owner.post("/meeting-groups", json={"name": "Team X"}).json()["id"]
    # list
    groups = owner.get("/meeting-groups").json()
    assert any(g["id"] == gid and g["name"] == "Team X" for g in groups)
    # add member
    owner.post(f"/meeting-groups/{gid}/members", json={"user_id": str(seeded["b"])})
    g = next(g for g in owner.get("/meeting-groups").json() if g["id"] == gid)
    assert str(seeded["b"]) in {m["user_id"] for m in g["members"]}
    # re-add is idempotent (still 201, still one member)
    owner.post(f"/meeting-groups/{gid}/members", json={"user_id": str(seeded["b"])})
    g = next(g for g in owner.get("/meeting-groups").json() if g["id"] == gid)
    assert len([m for m in g["members"] if m["user_id"] == str(seeded["b"])]) == 1
    # remove member
    assert owner.delete(f"/meeting-groups/{gid}/members/{seeded['b']}").status_code == 204
    g = next(g for g in owner.get("/meeting-groups").json() if g["id"] == gid)
    assert str(seeded["b"]) not in {m["user_id"] for m in g["members"]}
    # delete group
    assert owner.delete(f"/meeting-groups/{gid}").status_code == 204
    assert all(g["id"] != gid for g in owner.get("/meeting-groups").json())


def test_add_member_rejects_non_workspace_user(seeded):
    """A user who is not a member of the workspace cannot be added to a group."""
    owner = _client(seeded["ws"], seeded["a"])
    gid = owner.post("/meeting-groups", json={"name": "Team X"}).json()["id"]
    stranger = uuid.uuid4()
    r = owner.post(f"/meeting-groups/{gid}/members", json={"user_id": str(stranger)})
    assert r.status_code == 404, r.text


def test_share_to_unknown_group_404(seeded):
    owner = _client(seeded["ws"], seeded["a"])
    r = owner.post(
        f"/meetings/{seeded['a_private']}/shares", json={"group_id": str(uuid.uuid4())}
    )
    assert r.status_code == 404, r.text


# --- NUM-1363 (C5): the access state the sharing UI renders ---------------------
#
# The badge and the owner-only share control are driven entirely by three
# read-only fields the C5 frontend needs and C2 did not expose:
# `visibility`, `is_owner` (list + detail) and `shared_group_count` (list).
# These tests pin the contract the UI depends on — in particular that a
# non-owner is never told how many groups someone else's meeting is shared to.


def _row(client, meeting_id: str) -> dict:
    """The caller's own list row for ``meeting_id`` (asserts it is visible)."""
    r = client.get("/meetings")
    assert r.status_code == 200, r.text
    rows = [row for row in r.json() if row["meeting_id"] == meeting_id]
    assert rows, f"{meeting_id} not visible to this caller"
    return rows[0]


def test_list_badge_fields_private_owned(seeded):
    """An owner's unshared meeting reads as private, owned, shared to nobody."""
    owner = _client(seeded["ws"], seeded["a"])
    row = _row(owner, seeded["a_private"])
    assert row["visibility"] == "private"
    assert row["is_owner"] is True
    assert row["shared_group_count"] == 0


def test_list_share_count_tracks_share_and_unshare(seeded):
    """The owner's share count follows the real share list both ways."""
    owner = _client(seeded["ws"], seeded["a"])
    gid = _make_group_with(owner, "Deal team", seeded["b"])

    assert (
        owner.post(
            f"/meetings/{seeded['a_private']}/shares", json={"group_id": gid}
        ).status_code
        == 201
    )
    assert _row(owner, seeded["a_private"])["shared_group_count"] == 1
    # Still `private` as a baseline: a group share is not a workspace grant, and
    # the badge must read "Shared", never "Workspace".
    assert _row(owner, seeded["a_private"])["visibility"] == "private"

    assert (
        owner.delete(f"/meetings/{seeded['a_private']}/shares/{gid}").status_code == 204
    )
    assert _row(owner, seeded["a_private"])["shared_group_count"] == 0


def test_list_withholds_share_count_from_non_owner(seeded):
    """A non-owner who gained access via a group learns nothing about the share
    list: `is_owner` false and `shared_group_count` 0, even though the meeting is
    in fact shared to one group.

    This is the field the UI must not need — a listed, non-`workspace` meeting a
    caller does not own is by construction shared to a group they are in, so the
    badge can say "Shared" without being handed someone else's share count."""
    owner = _client(seeded["ws"], seeded["a"])
    gid = _make_group_with(owner, "Deal team", seeded["b"])
    owner.post(f"/meetings/{seeded['a_private']}/shares", json={"group_id": gid})

    member = _client(seeded["ws"], seeded["b"])
    row = _row(member, seeded["a_private"])
    assert row["is_owner"] is False
    assert row["shared_group_count"] == 0
    assert row["visibility"] == "private"


def test_list_visibility_reports_workspace_grant(seeded):
    """After a workspace flip, both the owner and a plain member see
    `visibility == "workspace"` — the widest badge, for everyone."""
    owner = _client(seeded["ws"], seeded["a"])
    assert (
        owner.put(
            f"/meetings/{seeded['a_private']}/visibility",
            json={"visibility": "workspace"},
        ).status_code
        == 200
    )
    member = _client(seeded["ws"], seeded["b"])
    assert _row(owner, seeded["a_private"])["visibility"] == "workspace"
    assert _row(member, seeded["a_private"])["visibility"] == "workspace"
    # ...and the member is still not the owner, so no share control for them.
    assert _row(member, seeded["a_private"])["is_owner"] is False


def test_detail_carries_owner_verdict(seeded):
    """`is_owner` on the detail route decides whether the share panel mounts.

    True for the uploader; false for a group member who can read the meeting but
    would be 403'd by every sharing mutation."""
    owner = _client(seeded["ws"], seeded["a"])
    gid = _make_group_with(owner, "Deal team", seeded["b"])
    owner.post(f"/meetings/{seeded['a_private']}/shares", json={"group_id": gid})

    r = owner.get(f"/meetings/{seeded['a_private']}")
    assert r.status_code == 200, r.text
    assert r.json()["is_owner"] is True
    assert r.json()["visibility"] == "private"

    member = _client(seeded["ws"], seeded["b"])
    r = member.get(f"/meetings/{seeded['a_private']}")
    assert r.status_code == 200, r.text
    assert r.json()["is_owner"] is False


def test_is_owner_matches_the_mutation_guard_for_non_owner(seeded):
    """`is_owner` must *predict* the owner-only guard, not merely describe the
    ACL read. A caller told `is_owner: false` is exactly the caller the share
    route refuses — so the UI never offers a control that cannot work."""
    owner = _client(seeded["ws"], seeded["a"])
    gid = _make_group_with(owner, "Deal team", seeded["b"])
    owner.post(f"/meetings/{seeded['a_private']}/shares", json={"group_id": gid})

    member = _client(seeded["ws"], seeded["b"])
    assert member.get(f"/meetings/{seeded['a_private']}").json()["is_owner"] is False
    # Same caller, same meeting: the mutation is refused.
    assert (
        member.post(
            f"/meetings/{seeded['a_private']}/shares", json={"group_id": gid}
        ).status_code
        == 403
    )


def test_null_owner_meeting_is_owned_by_nobody(seeded):
    """A NULL-uploader meeting (legacy row, or one whose uploader left) is owned
    by nobody: `is_owner` is false for every caller, so no one is offered a share
    control the backend would refuse. Fails closed."""
    db = SessionLocal()
    try:
        orphan = _new_meeting(db, seeded["ws"], uploaded_by=None, visibility="workspace")
        orphan_id = str(orphan.id)
        db.commit()
    finally:
        db.close()

    for who, role in ((seeded["a"], "rep"), (seeded["m"], "manager")):
        client = _client(seeded["ws"], who, role=role)
        assert _row(client, orphan_id)["is_owner"] is False
        assert client.get(f"/meetings/{orphan_id}").json()["is_owner"] is False


# --- NUM-1363: the roster the group member picker is built from -----------------


def test_share_candidates_lists_workspace_members(seeded):
    """Any member may read the roster — it grants no access, and without it a
    newly created group could never be populated (the picker would dead-end)."""
    member = _client(seeded["ws"], seeded["b"])
    r = member.get("/meeting-share-candidates")
    assert r.status_code == 200, r.text
    ids = {row["user_id"] for row in r.json()}
    assert ids == {str(seeded["a"]), str(seeded["b"]), str(seeded["m"])}
    # The picker labels rows by name/email, so both must come back.
    assert all(row["email"] for row in r.json())


def test_share_candidates_never_leaks_another_workspace(seeded):
    """The roster is workspace-scoped: a member of a different workspace is absent."""
    db = SessionLocal()
    other_ws_id = None
    other_user_id = None
    try:
        other_ws = _new_workspace(db)
        db.flush()
        outsider = _new_user(db)
        db.flush()
        _add_member(db, other_ws.id, outsider.id, "rep")
        other_ws_id = other_ws.id
        other_user_id = outsider.id
        db.commit()
    finally:
        db.close()

    r = _client(seeded["ws"], seeded["a"]).get("/meeting-share-candidates")
    assert r.status_code == 200, r.text
    assert str(other_user_id) not in {row["user_id"] for row in r.json()}

    # And the outsider's own roster shows only their workspace.
    r = _client(other_ws_id, other_user_id).get("/meeting-share-candidates")
    assert {row["user_id"] for row in r.json()} == {str(other_user_id)}
