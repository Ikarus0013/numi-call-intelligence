"""Tests for the per-recording ACL data model (NUM-1359, NUM-1290 C1).

Pins the two things the migration + models have to get right:

  * Visibility defaults — a NEW meeting is `private` (owner-only) via the DB
    server_default, and the 0057 backfill flips a pre-existing meeting to
    `workspace` non-destructively (nobody loses access to what they can see).
  * Constraints — a user can be in a group only once (unique group+user), and a
    meeting can be shared with a group only once (unique meeting+group).

Runs against the real migrated Postgres via the transactional ``db_session``
fixture (rolls back after each test). Every read carries an explicit
``workspace_id`` filter so the scope guard is satisfied without a bypass.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from app.models.meeting import Meeting
from app.models.meeting_acl import MeetingGroup, MeetingGroupMember, MeetingShare
from app.models.user import User
from app.models.workspace import Workspace


def _seed_ws_user(db) -> tuple[Workspace, User]:
    ws = Workspace(
        id=uuid.uuid4(),
        name="ACL WS",
        slug=f"acl-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
        consent_copy_version="2026-05-v1",
    )
    db.add(ws)
    db.flush()
    user = User(
        id=uuid.uuid4(),
        email=f"acl-{uuid.uuid4().hex[:8]}@example.com",
        name="ACL User",
        role="rep",
        password_hash="x",
        token_version=1,
    )
    db.add(user)
    db.flush()
    return ws, user


def _new_meeting(db, ws: Workspace, user: User, **overrides) -> Meeting:
    overrides.setdefault("title", "Meeting")
    m = Meeting(
        id=uuid.uuid4(),
        workspace_id=ws.id,
        uploaded_by_user_id=user.id,
        **overrides,
    )
    db.add(m)
    db.flush()
    return m


# --- visibility default + backfill ------------------------------------------

def test_new_meeting_defaults_to_private(db_session):
    """A freshly inserted meeting is owner-only by default (server_default)."""
    ws, user = _seed_ws_user(db_session)
    m = _new_meeting(db_session, ws, user)  # visibility not set -> DB default
    # Read the DB-assigned value back (scalar query bypasses the identity map's
    # unset attribute); scoped by workspace_id so the guard passes.
    visibility = (
        db_session.query(Meeting.visibility)
        .filter(Meeting.workspace_id == ws.id, Meeting.id == m.id)
        .scalar()
    )
    assert visibility == "private"


def test_backfill_flips_existing_meeting_to_workspace(db_session):
    """The 0057 backfill statement makes a pre-existing (private) meeting
    workspace-visible without touching any other column."""
    ws, user = _seed_ws_user(db_session)
    m = _new_meeting(db_session, ws, user, title="Keep me", visibility="private")

    # Exactly the migration's backfill, scoped to this row (the migration runs it
    # blanket over all pre-existing rows).
    db_session.query(Meeting).filter(
        Meeting.workspace_id == ws.id, Meeting.id == m.id
    ).update({Meeting.visibility: "workspace"}, synchronize_session=False)
    db_session.flush()

    # Read fresh columns (bypasses the identity map, which the bulk UPDATE with
    # synchronize_session=False does not touch).
    row = (
        db_session.query(Meeting.visibility, Meeting.title)
        .filter(Meeting.workspace_id == ws.id, Meeting.id == m.id)
        .one()
    )
    assert row.visibility == "workspace"
    assert row.title == "Keep me"  # non-destructive: other columns untouched


def test_backfill_flips_null_uploader_meeting_to_workspace(db_session):
    """A pre-existing meeting with no uploader (uploaded_by_user_id IS NULL —
    imported/orphaned rows) is still flipped to workspace by the blanket backfill.
    The migration UPDATE has no uploader predicate, so these rows must not be
    silently left private (which would drop them out of everyone's view once
    enforcement lands in NUM-1290 C2)."""
    ws, _ = _seed_ws_user(db_session)
    m = Meeting(
        id=uuid.uuid4(),
        workspace_id=ws.id,
        uploaded_by_user_id=None,
        title="No uploader",
        visibility="private",
    )
    db_session.add(m)
    db_session.flush()

    # Exactly the migration's blanket backfill, scoped to this row.
    db_session.query(Meeting).filter(
        Meeting.workspace_id == ws.id, Meeting.id == m.id
    ).update({Meeting.visibility: "workspace"}, synchronize_session=False)
    db_session.flush()

    row = (
        db_session.query(Meeting.visibility, Meeting.uploaded_by_user_id)
        .filter(Meeting.workspace_id == ws.id, Meeting.id == m.id)
        .one()
    )
    assert row.visibility == "workspace"
    assert row.uploaded_by_user_id is None  # uploader untouched; only visibility flipped


def test_visibility_accepts_both_enum_values(db_session):
    ws, user = _seed_ws_user(db_session)
    m = _new_meeting(db_session, ws, user, visibility="workspace")
    got = (
        db_session.query(Meeting.visibility)
        .filter(Meeting.workspace_id == ws.id, Meeting.id == m.id)
        .scalar()
    )
    assert got == "workspace"


# --- group membership uniqueness --------------------------------------------

def test_group_member_unique_group_user(db_session):
    ws, user = _seed_ws_user(db_session)
    group = MeetingGroup(id=uuid.uuid4(), workspace_id=ws.id, name="Team")
    db_session.add(group)
    db_session.flush()

    db_session.add(
        MeetingGroupMember(
            id=uuid.uuid4(), workspace_id=ws.id, group_id=group.id, user_id=user.id
        )
    )
    db_session.flush()

    # Savepoint so the expected IntegrityError rolls back cleanly without
    # poisoning the outer transactional fixture.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                MeetingGroupMember(
                    id=uuid.uuid4(),
                    workspace_id=ws.id,
                    group_id=group.id,
                    user_id=user.id,
                )
            )


def test_group_member_allows_same_user_in_different_group(db_session):
    ws, user = _seed_ws_user(db_session)
    g1 = MeetingGroup(id=uuid.uuid4(), workspace_id=ws.id, name="Team A")
    g2 = MeetingGroup(id=uuid.uuid4(), workspace_id=ws.id, name="Team B")
    db_session.add_all([g1, g2])
    db_session.flush()

    db_session.add_all([
        MeetingGroupMember(
            id=uuid.uuid4(), workspace_id=ws.id, group_id=g1.id, user_id=user.id
        ),
        MeetingGroupMember(
            id=uuid.uuid4(), workspace_id=ws.id, group_id=g2.id, user_id=user.id
        ),
    ])
    db_session.flush()  # no unique violation across different groups

    count = (
        db_session.query(MeetingGroupMember)
        .filter(MeetingGroupMember.workspace_id == ws.id)
        .count()
    )
    assert count == 2


# --- meeting share uniqueness -----------------------------------------------

def test_meeting_share_unique_meeting_group(db_session):
    ws, user = _seed_ws_user(db_session)
    m = _new_meeting(db_session, ws, user)
    group = MeetingGroup(id=uuid.uuid4(), workspace_id=ws.id, name="Team")
    db_session.add(group)
    db_session.flush()

    db_session.add(
        MeetingShare(
            id=uuid.uuid4(), workspace_id=ws.id, meeting_id=m.id, group_id=group.id
        )
    )
    db_session.flush()

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                MeetingShare(
                    id=uuid.uuid4(),
                    workspace_id=ws.id,
                    meeting_id=m.id,
                    group_id=group.id,
                )
            )


def test_meeting_share_allows_two_groups(db_session):
    ws, user = _seed_ws_user(db_session)
    m = _new_meeting(db_session, ws, user)
    g1 = MeetingGroup(id=uuid.uuid4(), workspace_id=ws.id, name="Team A")
    g2 = MeetingGroup(id=uuid.uuid4(), workspace_id=ws.id, name="Team B")
    db_session.add_all([g1, g2])
    db_session.flush()

    db_session.add_all([
        MeetingShare(
            id=uuid.uuid4(), workspace_id=ws.id, meeting_id=m.id, group_id=g1.id
        ),
        MeetingShare(
            id=uuid.uuid4(), workspace_id=ws.id, meeting_id=m.id, group_id=g2.id
        ),
    ])
    db_session.flush()  # a meeting can be shared with multiple groups

    count = (
        db_session.query(MeetingShare)
        .filter(MeetingShare.workspace_id == ws.id, MeetingShare.meeting_id == m.id)
        .count()
    )
    assert count == 2
