"""Tests for scripts/set_product_mode.py (NUM-1152).

Exercises the resolve + mutate core against the transactional db_session
fixture. The CLI's argparse/SessionLocal shell is a thin wrapper over these
functions, so covering them proves the demo/trial provisioning recipe.
"""

from __future__ import annotations

import os
import sys
import uuid

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import set_product_mode as spm  # noqa: E402

from app.models.user import User  # noqa: E402
from app.models.workspace import Workspace, WorkspaceMember  # noqa: E402


def _make_workspace(db, *, name="WS", product_mode="sales") -> Workspace:
    # product_mode defaults to "sales" here (NOT the model default, which is
    # "meeting" since NUM-1520) so the sales->meeting flip tests keep
    # exercising a real transition.
    ws = Workspace(
        id=uuid.uuid4(),
        name=name,
        slug=f"s-{uuid.uuid4().hex[:8]}",
        product_mode=product_mode,
    )
    db.add(ws)
    db.flush()
    return ws


def _make_user(db, email: str, *, active_workspace_id=None) -> User:
    user = User(
        id=uuid.uuid4(),
        email=email,
        name=email.split("@")[0],
        role="manager",
        password_hash=None,
        token_version=1,
        active_workspace_id=active_workspace_id,
    )
    db.add(user)
    db.flush()
    return user


def _add_member(db, ws, user, role="manager"):
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role=role))
    db.flush()


def test_new_workspace_defaults_to_meeting(db_session):
    """NUM-1520: a bare workspace defaults to the meeting assistant."""
    ws = Workspace(id=uuid.uuid4(), name="bare", slug=f"s-{uuid.uuid4().hex[:8]}")
    db_session.add(ws)
    db_session.flush()
    assert ws.product_mode == "meeting"


def test_set_meeting_by_workspace_id(db_session):
    ws = _make_workspace(db_session)
    resolved = spm.resolve_workspace(db_session, workspace_id=ws.id)
    previous = spm.set_product_mode(db_session, resolved, "meeting")
    assert previous == "sales"
    db_session.refresh(ws)
    assert ws.product_mode == "meeting"


def test_set_meeting_by_email_single_workspace(db_session):
    ws = _make_workspace(db_session)
    user = _make_user(db_session, "demo@numigtm.com")
    _add_member(db_session, ws, user)

    resolved = spm.resolve_workspace(db_session, email="demo@numigtm.com")
    assert resolved.id == ws.id
    spm.set_product_mode(db_session, resolved, "meeting")
    db_session.refresh(ws)
    assert ws.product_mode == "meeting"


def test_email_resolution_is_case_insensitive(db_session):
    ws = _make_workspace(db_session)
    user = _make_user(db_session, "Ruben@Zaandata.com")
    _add_member(db_session, ws, user)

    resolved = spm.resolve_workspace(db_session, email="ruben@zaandata.com")
    assert resolved.id == ws.id


def test_email_prefers_active_workspace(db_session):
    ws_old = _make_workspace(db_session, name="old")
    ws_active = _make_workspace(db_session, name="active")
    user = _make_user(
        db_session, "multi@numigtm.com", active_workspace_id=ws_active.id
    )
    _add_member(db_session, ws_old, user)
    _add_member(db_session, ws_active, user)

    resolved = spm.resolve_workspace(db_session, email="multi@numigtm.com")
    assert resolved.id == ws_active.id


def test_ambiguous_email_without_active_raises(db_session):
    ws_a = _make_workspace(db_session, name="a")
    ws_b = _make_workspace(db_session, name="b")
    user = _make_user(db_session, "amb@numigtm.com")
    _add_member(db_session, ws_a, user)
    _add_member(db_session, ws_b, user)

    with pytest.raises(spm.ResolveError, match="multiple workspaces"):
        spm.resolve_workspace(db_session, email="amb@numigtm.com")


def test_unknown_email_raises(db_session):
    with pytest.raises(spm.ResolveError, match="no user"):
        spm.resolve_workspace(db_session, email="nobody@numigtm.com")


def test_unknown_workspace_raises(db_session):
    with pytest.raises(spm.ResolveError, match="not found"):
        spm.resolve_workspace(db_session, workspace_id=uuid.uuid4())


def test_set_same_mode_is_noop(db_session):
    ws = _make_workspace(db_session)
    spm.set_product_mode(db_session, ws, "meeting")
    # Second call returns the current value unchanged (previous == target).
    previous = spm.set_product_mode(db_session, ws, "meeting")
    assert previous == "meeting"
    db_session.refresh(ws)
    assert ws.product_mode == "meeting"


def test_requires_exactly_one_selector(db_session):
    with pytest.raises(spm.ResolveError, match="exactly one"):
        spm.resolve_workspace(db_session)
    with pytest.raises(spm.ResolveError, match="exactly one"):
        spm.resolve_workspace(
            db_session, workspace_id=uuid.uuid4(), email="x@y.com"
        )
