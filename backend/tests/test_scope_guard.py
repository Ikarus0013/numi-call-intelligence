"""Tests for the workspace scope guard (NUM-457).

Covers:
- Unscoped query against a marked model raises WorkspaceScopeMissing.
- Same query scoped by workspace_id passes.
- ``with_unscoped()`` block disables the guard.
- The allowlist file stays in sync with actual call sites in the tree.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.scope import WorkspaceScopeMissing, with_unscoped
from app.models.call import Call
from app.models.meeting_acl import MeetingGroupMember, MeetingShare
from app.models.workspace import Workspace


BACKEND_ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST_PATH = BACKEND_ROOT / "app" / "core" / "scope_allowlist.txt"
_GUARD_DEFINITION_FILE = "app/core/scope.py"
_BYPASS_PATTERN = re.compile(r"\bwith_unscoped\s*\(|@unscoped_legacy\b")


# ---------------------------------------------------------------------------
# Behavior tests against a real Session.
# ---------------------------------------------------------------------------

def test_unscoped_query_against_call_raises(db_session: Session, auth_seed):
    """A Call query without workspace_id must raise WorkspaceScopeMissing."""
    workspace, _, _ = auth_seed

    with pytest.raises(WorkspaceScopeMissing):
        db_session.query(Call).filter(Call.id == uuid.uuid4()).first()


def test_scoped_query_against_call_passes(db_session: Session, auth_seed):
    """A Call query with workspace_id passes the guard."""
    workspace, _, _ = auth_seed

    # Should not raise.
    result = (
        db_session.query(Call)
        .filter(Call.workspace_id == workspace.id, Call.id == uuid.uuid4())
        .first()
    )
    assert result is None  # no rows seeded; guard let the query through


# ---------------------------------------------------------------------------
# NUM-1362 (NUM-1290 C4): the per-recording ACL tables are workspace-scoped, so
# no ACL read (membership / share lookup) can escape the workspace boundary —
# even though group_id/meeting_id already imply a workspace. A negative case per
# table proves the guard rejects the unscoped read; the enforcement query in
# app.services.meeting_acl always carries workspace_id, so it stays inside it.
# ---------------------------------------------------------------------------

def test_unscoped_query_against_meeting_share_raises(db_session: Session, auth_seed):
    """A meeting_shares read without workspace_id must be rejected."""
    with pytest.raises(WorkspaceScopeMissing):
        (
            db_session.query(MeetingShare)
            .filter(MeetingShare.meeting_id == uuid.uuid4())
            .first()
        )


def test_scoped_query_against_meeting_share_passes(db_session: Session, auth_seed):
    """A meeting_shares read scoped by workspace_id passes the guard."""
    workspace, _, _ = auth_seed
    result = (
        db_session.query(MeetingShare)
        .filter(
            MeetingShare.workspace_id == workspace.id,
            MeetingShare.meeting_id == uuid.uuid4(),
        )
        .first()
    )
    assert result is None  # no rows seeded; guard let the query through


def test_unscoped_query_against_group_member_raises(db_session: Session, auth_seed):
    """A meeting_group_members read without workspace_id must be rejected."""
    with pytest.raises(WorkspaceScopeMissing):
        (
            db_session.query(MeetingGroupMember)
            .filter(MeetingGroupMember.user_id == uuid.uuid4())
            .first()
        )


def test_with_unscoped_allows_unscoped_query(db_session: Session, auth_seed):
    """``with_unscoped()`` disables the guard for the body of its block."""
    with with_unscoped():
        result = db_session.query(Call).filter(Call.id == uuid.uuid4()).first()
    assert result is None


def test_unscoped_update_against_call_raises(db_session: Session, auth_seed):
    """UPDATEs are guarded the same as SELECTs."""
    with pytest.raises(WorkspaceScopeMissing):
        (
            db_session.query(Call)
            .filter(Call.id == uuid.uuid4())
            .update({"status": "done"})
        )


def test_unscoped_delete_against_call_raises(db_session: Session, auth_seed):
    """DELETEs are guarded the same as SELECTs."""
    with pytest.raises(WorkspaceScopeMissing):
        (
            db_session.query(Call)
            .filter(Call.id == uuid.uuid4())
            .delete()
        )


# ---------------------------------------------------------------------------
# NUM-1196: post-commit attribute access on a workspace-scoped model.
# ---------------------------------------------------------------------------

def test_commit_then_attribute_access_on_scoped_model_passes(db_engine):
    """After ``commit()``, reading an attribute of a scoped model must not raise.

    The trap (NUM-1196): a ``commit()`` with ``expire_on_commit=True`` expires
    every attribute on loaded ORM objects, so the next attribute read fires a
    lazy PK-identity reload — a SELECT with no ``workspace_id`` filter that the
    scope guard used to reject with a misleading ``WorkspaceScopeMissing``.

    This test deliberately builds its session with ``expire_on_commit=True``
    (the *old* sync ``SessionLocal`` behaviour) so the commit really does expire
    attributes and exercises the reload path — proving the guard's
    ``is_column_load`` skip, not just the session-config half of the fix. The
    session joins the engine transaction via a savepoint so the real
    ``commit()`` runs but everything rolls back at teardown.
    """
    connection = db_engine.connect()
    trans = connection.begin()
    session = Session(
        bind=connection,
        expire_on_commit=True,
        join_transaction_mode="create_savepoint",
    )
    try:
        workspace = Workspace(
            id=uuid.uuid4(),
            name="NUM-1196 Workspace",
            slug=f"test-{uuid.uuid4().hex[:8]}",
            consent_attested=True,
            consent_copy_version="2026-05-v1",
        )
        session.add(workspace)
        session.flush()

        call = Call(
            id=uuid.uuid4(),
            workspace_id=workspace.id,
            source="manual_upload",
        )
        session.add(call)
        session.commit()  # expires every attribute on `call`

        # Touching an expired attribute fires the PK-identity reload. Before
        # NUM-1196 this raised WorkspaceScopeMissing; now it must return the
        # value untouched.
        assert call.workspace_id == workspace.id
    finally:
        session.close()
        trans.rollback()
        connection.close()


def test_sync_sessionlocal_does_not_expire_on_commit():
    """NUM-1196: the sync SessionLocal must match the async one and keep
    attributes readable after ``commit()`` (no lazy reload → no guard trip)."""
    assert SessionLocal.kw.get("expire_on_commit") is False


# ---------------------------------------------------------------------------
# Allowlist sync test.
# ---------------------------------------------------------------------------

def _parse_allowlist() -> set[str]:
    entries: set[str] = set()
    for line in ALLOWLIST_PATH.read_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        entries.add(stripped)
    return entries


def _grep_bypass_sites() -> set[str]:
    """Find every file under app/ and tests/ that uses the bypass.

    The guard definition file itself (``app/core/scope.py``) is excluded
    — it defines the bypass and isn't a "user" of it.
    """
    found: set[str] = set()
    roots = [BACKEND_ROOT / "app", BACKEND_ROOT / "tests"]
    for root in roots:
        for path in root.rglob("*.py"):
            rel = path.relative_to(BACKEND_ROOT).as_posix()
            if rel == _GUARD_DEFINITION_FILE:
                continue
            try:
                text = path.read_text()
            except OSError:
                continue
            if _BYPASS_PATTERN.search(text):
                found.add(rel)
    return found


def test_allowlist_matches_actual_bypass_sites():
    """Every file using with_unscoped()/unscoped_legacy must be allowlisted.

    Failure modes this catches:
    - A new caller added the bypass without justification.
    - A caller migrated off the bypass but the allowlist wasn't updated.
    """
    allowlisted = _parse_allowlist()
    actual = _grep_bypass_sites()

    missing_from_allowlist = actual - allowlisted
    extra_in_allowlist = allowlisted - actual

    assert not missing_from_allowlist, (
        f"Files use the workspace-scope bypass but are not in "
        f"{ALLOWLIST_PATH.relative_to(BACKEND_ROOT)}:\n  "
        + "\n  ".join(sorted(missing_from_allowlist))
        + "\nAdd them (with justification) or remove the bypass."
    )
    assert not extra_in_allowlist, (
        f"Files are allowlisted but no longer use the bypass — drop them "
        f"from {ALLOWLIST_PATH.relative_to(BACKEND_ROOT)}:\n  "
        + "\n  ".join(sorted(extra_in_allowlist))
    )
