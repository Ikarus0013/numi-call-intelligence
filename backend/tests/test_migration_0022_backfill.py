"""Backfill tests for migration 0022 (NUM-669).

Asserts that ``backfill_counter_columns`` correctly recomputes
``workspaces.calls_processed`` and ``workspaces.first_call_at`` from
the existing ``calls`` rows in status ``done``:

- counts only calls with ``status = 'done'`` (pending/error excluded)
- earliest ``first_call_at`` per workspace from those rows
- workspaces with no processed calls retain ``calls_processed = 0`` /
  ``first_call_at = NULL``
- isolation: each workspace's counts are independent

Importlib is used to load the migration module by file path because
alembic versions are not part of any importable package.
"""

from __future__ import annotations

import importlib.util
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.core.scope import with_unscoped
from app.models.call import Call
from app.models.workspace import Workspace


MIGRATION_PATH = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "0022_workspace_plan_and_paywall_unlocked.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("mig_0022", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def mig():
    return _load_migration()


def _ws(db: Session, label: str) -> Workspace:
    workspace = Workspace(
        id=uuid.uuid4(),
        name=f"WS {label}",
        slug=f"mig0022-{label}-{uuid.uuid4().hex[:8]}",
    )
    db.add(workspace)
    db.flush()
    return workspace


def _call(
    db: Session,
    workspace_id: uuid.UUID,
    status: str,
    created_at: datetime | None = None,
) -> Call:
    call = Call(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        source="manual_upload",
        status=status,
    )
    db.add(call)
    db.flush()
    if created_at is not None:
        db.execute(
            sa.text("UPDATE calls SET created_at = :ts WHERE id = :id"),
            {"ts": created_at, "id": call.id},
        )
        db.flush()
        # NUM-1195: refresh() SELECTs the calls row by primary key only, which
        # trips the NUM-396 workspace scope guard. This is migration-backfill
        # test setup with a known row — the same exact-scope bypass pattern as
        # the other allowlisted test teardowns (see scope_allowlist.txt).
        with with_unscoped():
            db.refresh(call)
    return call


def test_backfill_counts_only_done_calls(db_session: Session, mig):
    ws = _ws(db_session, "a")
    _call(db_session, ws.id, "done")
    _call(db_session, ws.id, "done")
    _call(db_session, ws.id, "pending")
    _call(db_session, ws.id, "error")
    _call(db_session, ws.id, "transcribing")

    mig.backfill_counter_columns(db_session.connection())
    db_session.expire(ws)

    refreshed = db_session.get(Workspace, ws.id)
    assert refreshed.calls_processed == 2


def test_backfill_sets_first_call_at_to_earliest_done(db_session: Session, mig):
    ws = _ws(db_session, "b")
    base = datetime(2026, 5, 1, 12, 0, 0, tzinfo=timezone.utc)
    # Earliest call is pending and must NOT win; earliest done determines stamp.
    _call(db_session, ws.id, "pending", created_at=base - timedelta(days=2))
    earliest_done = _call(db_session, ws.id, "done", created_at=base)
    _call(db_session, ws.id, "done", created_at=base + timedelta(hours=3))

    mig.backfill_counter_columns(db_session.connection())
    db_session.expire(ws)

    refreshed = db_session.get(Workspace, ws.id)
    assert refreshed.calls_processed == 2
    # workspaces.first_call_at is timestamptz, so the driver returns an aware
    # datetime in the server's session timezone (not necessarily UTC). Compare
    # instants directly — aware == aware — instead of assuming the session tz
    # is UTC via .replace(). calls.created_at (naive TIMESTAMP) round-trips
    # through the same session tz on write and backfill, so the instant holds.
    assert refreshed.first_call_at is not None
    assert refreshed.first_call_at == base


def test_backfill_skips_workspace_with_no_done_calls(db_session: Session, mig):
    ws = _ws(db_session, "c")
    _call(db_session, ws.id, "pending")
    _call(db_session, ws.id, "error")

    mig.backfill_counter_columns(db_session.connection())
    db_session.expire(ws)

    refreshed = db_session.get(Workspace, ws.id)
    assert refreshed.calls_processed == 0
    assert refreshed.first_call_at is None


def test_backfill_isolated_per_workspace(db_session: Session, mig):
    ws1 = _ws(db_session, "iso1")
    ws2 = _ws(db_session, "iso2")
    _call(db_session, ws1.id, "done")
    _call(db_session, ws1.id, "done")
    _call(db_session, ws1.id, "done")
    _call(db_session, ws2.id, "done")

    mig.backfill_counter_columns(db_session.connection())
    db_session.expire(ws1)
    db_session.expire(ws2)

    assert db_session.get(Workspace, ws1.id).calls_processed == 3
    assert db_session.get(Workspace, ws2.id).calls_processed == 1


def test_backfill_preserves_explicit_first_call_at(db_session: Session, mig):
    """If a workspace already has first_call_at set (e.g. stamped live by the
    counter increment before this migration runs), COALESCE keeps it."""
    ws = _ws(db_session, "preserve")
    preset = datetime(2026, 4, 15, 9, 0, 0, tzinfo=timezone.utc)
    db_session.execute(
        sa.text("UPDATE workspaces SET first_call_at = :ts WHERE id = :id"),
        {"ts": preset, "id": ws.id},
    )
    db_session.flush()
    _call(
        db_session,
        ws.id,
        "done",
        created_at=datetime(2026, 5, 1, 12, 0, 0, tzinfo=timezone.utc),
    )

    mig.backfill_counter_columns(db_session.connection())
    db_session.expire(ws)

    refreshed = db_session.get(Workspace, ws.id)
    assert refreshed.calls_processed == 1
    # Aware-vs-aware instant comparison; see tz note in
    # test_backfill_sets_first_call_at_to_earliest_done.
    assert refreshed.first_call_at == preset
