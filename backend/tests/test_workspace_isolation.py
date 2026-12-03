"""Cross-tenant isolation integration tests (NUM-396).

Seeds two independent workspaces, each with a call + transcript +
coaching result, then asserts that every workspace-scoped repo read:

- returns only the calling workspace's rows, and
- returns an *empty result* (None / []) for another workspace's ids —
  never an error and never the other tenant's data.

Also asserts the scope guard still fires for an unscoped transcript query
now that ``Transcript`` is workspace-scoped.

Runs against the real Postgres configured for the test session; the
``db_session`` fixture rolls everything back afterwards.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy.orm import Session

from app.core.scope import WorkspaceScopeMissing
from app.models.call import Call
from app.models.coaching_result import CoachingResult
from app.models.transcript import Transcript
from app.models.workspace import Workspace
from app.repos import calls as calls_repo
from app.repos import coaching as coaching_repo
from app.repos import transcripts as transcripts_repo


@dataclass
class Tenant:
    workspace: Workspace
    call: Call
    transcript: Transcript
    coaching: CoachingResult


def _seed_tenant(db: Session, label: str) -> Tenant:
    """Create a workspace with one call, transcript, and coaching result."""
    workspace = Workspace(
        id=uuid.uuid4(),
        name=f"Tenant {label}",
        slug=f"iso-{label}-{uuid.uuid4().hex[:8]}",
    )
    db.add(workspace)
    db.flush()

    call = Call(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        source="manual_upload",
        status="done",
    )
    db.add(call)
    db.flush()

    transcript = Transcript(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        call_id=call.id,
        language="de",
        full_text=f"confidential transcript for tenant {label}",
        segments=[{"speaker": "rep", "text": "hallo"}],
    )
    db.add(transcript)

    coaching = CoachingResult(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        call_id=call.id,
        overall_score=80,
        summary=f"summary {label}",
        strengths=["a"],
        improvements=["b"],
        objection_handling_score=70,
        discovery_score=75,
        issue_tags=[],
    )
    db.add(coaching)
    db.flush()

    return Tenant(workspace=workspace, call=call, transcript=transcript, coaching=coaching)


@pytest.fixture()
def two_tenants(db_session: Session) -> tuple[Tenant, Tenant]:
    a = _seed_tenant(db_session, "a")
    b = _seed_tenant(db_session, "b")
    return a, b


# ---------------------------------------------------------------------------
# Calls
# ---------------------------------------------------------------------------

def test_calls_repo_returns_only_own_rows(db_session: Session, two_tenants):
    a, b = two_tenants

    # Own row is visible.
    assert calls_repo.get_call(a.workspace.id, a.call.id, db_session) is not None
    # Other tenant's call id, scoped to A, is an empty result — not B's row.
    assert calls_repo.get_call(a.workspace.id, b.call.id, db_session) is None

    rows_a, total_a = calls_repo.list_calls(a.workspace.id, db_session)
    listed_ids = {call.id for call, _user in rows_a}
    assert a.call.id in listed_ids
    assert b.call.id not in listed_ids
    assert total_a == len(rows_a) == 1


# ---------------------------------------------------------------------------
# Transcripts (the table added by NUM-396)
# ---------------------------------------------------------------------------

def test_transcripts_repo_returns_only_own_rows(db_session: Session, two_tenants):
    a, b = two_tenants

    own = transcripts_repo.get_by_call_id(a.workspace.id, a.call.id, db_session)
    assert own is not None
    assert own.id == a.transcript.id

    # Cross-tenant read by call_id -> empty, never B's transcript text.
    assert transcripts_repo.get_by_call_id(a.workspace.id, b.call.id, db_session) is None
    # Cross-tenant read by transcript id -> empty.
    assert transcripts_repo.get(a.workspace.id, b.transcript.id, db_session) is None


def test_unscoped_transcript_query_raises(db_session: Session, two_tenants):
    """Transcript is now workspace-scoped: a query without workspace_id raises."""
    with pytest.raises(WorkspaceScopeMissing):
        db_session.query(Transcript).filter(
            Transcript.call_id == uuid.uuid4()
        ).first()


# ---------------------------------------------------------------------------
# Coaching results
# ---------------------------------------------------------------------------

def test_coaching_repo_returns_only_own_rows(db_session: Session, two_tenants):
    a, b = two_tenants

    assert (
        coaching_repo.get_by_call_id(a.workspace.id, a.call.id, db_session) is not None
    )
    # Cross-tenant read -> empty result set.
    assert (
        coaching_repo.get_by_call_id(a.workspace.id, b.call.id, db_session) is None
    )

    mapped = coaching_repo.list_by_call_ids(
        a.workspace.id, [a.call.id, b.call.id], db_session
    )
    assert a.call.id in mapped
    assert b.call.id not in mapped
