"""Tests for the audit log (NUM-404).

Covers the synchronous write path, per-workspace hash chaining, tamper
detection, append-only DB enforcement, GDPR PII redaction, and the scoped
read repo. The async read buffer (a cross-session daemon worker) is exercised
by the manual smoke documented on the issue, not here, because the
roll-back-per-test fixture can't share uncommitted rows with the worker's
own session.
"""

from __future__ import annotations

import types
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.audit_event import AuditEvent
from app.repos import audit as audit_repo
from app.services import audit


def _ctx(workspace_id, user_id):
    return audit.AuditContext(
        workspace_id=workspace_id,
        actor_user_id=user_id,
        actor_type=audit.Actor.USER,
        ip="203.0.113.7",
        user_agent="pytest/1.0",
        request_id=uuid.uuid4(),
    )


# --- Pure helpers (no DB) ----------------------------------------------------

def test_canonical_json_is_key_order_independent():
    a = audit._canonical_json({"b": 1, "a": 2})
    b = audit._canonical_json({"a": 2, "b": 1})
    assert a == b


def test_compute_row_hash_chains_on_prev():
    fields = {"x": 1}
    genesis = audit._compute_row_hash(None, fields)
    chained = audit._compute_row_hash(genesis, fields)
    assert len(genesis) == 32
    assert genesis != chained  # prev_hash feeds into the next hash


def test_coerce_ip_accepts_valid_rejects_garbage():
    assert audit._coerce_ip("203.0.113.7") == "203.0.113.7"
    assert audit._coerce_ip("not-an-ip") is None
    assert audit._coerce_ip(None) is None


def test_fields_from_request_parses_headers():
    req = types.SimpleNamespace(
        client=types.SimpleNamespace(host="198.51.100.4"),
        headers={"User-Agent": "ua", "X-Request-ID": str(uuid.uuid4())},
    )
    # dict needs .get — SimpleNamespace headers is a dict, which has .get.
    fields = audit.fields_from_request(req)
    assert fields["ip"] == "198.51.100.4"
    assert fields["user_agent"] == "ua"
    assert isinstance(fields["request_id"], uuid.UUID)


def test_fields_from_request_bad_request_id_is_none():
    req = types.SimpleNamespace(client=None, headers={"X-Request-ID": "nope"})
    assert audit.fields_from_request(req)["request_id"] is None


# --- Write path + chaining ---------------------------------------------------

def test_record_builds_verifiable_chain(db_session: Session, auth_seed):
    workspace, user, _ = auth_seed
    ctx = _ctx(workspace.id, user.id)

    events = [
        audit.record(db_session, ctx, audit.Action.CALL_WRITE, audit.Target.CALL,
                     target_id=uuid.uuid4(), metadata={"i": i})
        for i in range(3)
    ]

    assert events[0].prev_hash is None  # genesis
    assert events[1].prev_hash == events[0].row_hash
    assert events[2].prev_hash == events[1].row_hash

    result = audit.verify_chain(db_session, workspace.id)
    assert result.ok
    assert result.checked == 3


def test_record_metadata_persisted(db_session: Session, auth_seed):
    workspace, user, _ = auth_seed
    ev = audit.record(
        db_session, _ctx(workspace.id, user.id),
        audit.Action.CALL_WRITE, audit.Target.CALL,
        target_id=uuid.uuid4(), metadata={"op": "update_call", "n": 5},
    )
    fetched = (
        db_session.query(AuditEvent)
        .filter(AuditEvent.workspace_id == workspace.id, AuditEvent.id == ev.id)
        .one()
    )
    assert fetched.audit_metadata == {"op": "update_call", "n": 5}
    assert str(fetched.ip) == "203.0.113.7"


# --- Read repo ---------------------------------------------------------------

def test_repo_query_filters_by_action(db_session: Session, auth_seed):
    workspace, user, _ = auth_seed
    ctx = _ctx(workspace.id, user.id)
    audit.record(db_session, ctx, audit.Action.CALL_WRITE, audit.Target.CALL, target_id=uuid.uuid4())
    audit.record(db_session, ctx, audit.Action.AUTH_LOGIN, audit.Target.USER, target_id=user.id)

    rows, total = audit_repo.query_events(workspace.id, db_session, action_type="auth.login")
    assert total == 1
    assert rows[0].action_type == "auth.login"


def test_repo_query_scoped_to_workspace(db_session: Session, auth_seed):
    workspace, user, _ = auth_seed
    audit.record(db_session, _ctx(workspace.id, user.id), audit.Action.CALL_WRITE,
                 audit.Target.CALL, target_id=uuid.uuid4())
    # A different workspace id sees nothing.
    rows, total = audit_repo.query_events(uuid.uuid4(), db_session)
    assert total == 0 and rows == []


# --- Append-only enforcement -------------------------------------------------

def test_delete_blocked_by_trigger(db_session: Session, auth_seed):
    workspace, user, _ = auth_seed
    audit.record(db_session, _ctx(workspace.id, user.id), audit.Action.CALL_WRITE,
                 audit.Target.CALL, target_id=uuid.uuid4())
    with pytest.raises(Exception):
        with db_session.begin_nested():
            db_session.execute(
                text("DELETE FROM audit_events WHERE workspace_id = :w"),
                {"w": str(workspace.id)},
            )


def test_update_blocked_by_trigger(db_session: Session, auth_seed):
    workspace, user, _ = auth_seed
    audit.record(db_session, _ctx(workspace.id, user.id), audit.Action.CALL_WRITE,
                 audit.Target.CALL, target_id=uuid.uuid4())
    with pytest.raises(Exception):
        with db_session.begin_nested():
            db_session.execute(
                text("UPDATE audit_events SET action_type='x' WHERE workspace_id = :w"),
                {"w": str(workspace.id)},
            )


# --- Tamper detection --------------------------------------------------------

def test_verify_chain_detects_tampered_row(db_session: Session, auth_seed):
    workspace, user, _ = auth_seed
    audit.record(db_session, _ctx(workspace.id, user.id), audit.Action.CALL_WRITE,
                 audit.Target.CALL, target_id=uuid.uuid4())
    last_hash = (
        db_session.query(AuditEvent.row_hash)
        .filter(AuditEvent.workspace_id == workspace.id)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(1).scalar()
    )
    bogus_id = uuid.uuid4()
    # INSERT bypasses the append-only trigger; row_hash won't match its content.
    db_session.execute(
        text(
            "INSERT INTO audit_events (id, workspace_id, actor_type, action_type, "
            "target_type, metadata, prev_hash, row_hash) VALUES "
            "(:id, :w, 'user', 'call.write', 'call', '{}'::jsonb, :prev, :bogus)"
        ),
        {"id": str(bogus_id), "w": str(workspace.id), "prev": last_hash, "bogus": b"\x00" * 32},
    )
    result = audit.verify_chain(db_session, workspace.id)
    assert not result.ok
    assert result.first_broken_id == bogus_id


# --- GDPR redaction ----------------------------------------------------------

def test_purge_pii_redacts_and_chain_still_verifies(db_session: Session, auth_seed):
    workspace, user, _ = auth_seed
    ctx = _ctx(workspace.id, user.id)
    audit.record(db_session, ctx, audit.Action.CALL_WRITE, audit.Target.CALL,
                 target_id=uuid.uuid4(), metadata={"email": "x@y.com", "op": "update"})
    audit.record(db_session, ctx, audit.Action.CALL_WRITE, audit.Target.CALL, target_id=uuid.uuid4())

    affected = audit.purge_pii(db_session, workspace.id, user.id)
    assert affected == 2

    row = (
        db_session.query(AuditEvent)
        .filter(AuditEvent.workspace_id == workspace.id)
        .order_by(AuditEvent.created_at.asc())
        .first()
    )
    assert row.ip is None
    assert row.redacted_at is not None
    assert row.audit_metadata["email"] == "[redacted]"
    assert row.audit_metadata["op"] == "update"  # non-PII preserved

    # Redacted rows are skipped for content recompute but linkage still holds.
    result = audit.verify_chain(db_session, workspace.id)
    assert result.ok
