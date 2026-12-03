"""NUM-865: GET /calls/{id} must survive the first coaching view.

The first-view path stamps ``workspaces.first_coaching_viewed_at`` and
commits mid-request. The commit expires every ORM object in the session,
and before the fix the serialization code then lazy-refreshed the Call
(a workspace-scoped model) with a bare pk SELECT — tripping the scope
guard and turning the very first coaching view per workspace into a 500.
The NUM-864 suite worked around this by pre-stamping the flag; these
tests exercise the un-stamped path on purpose.

Real-Postgres integration tests (conftest ``db_session``) with auth
stubbed via dependency override, same pattern as test_c9_pipeline_wiring.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.core.auth import get_principal
from app.core.database import get_db
from app.core.principal import Principal
from app.main import app
from app.models.call import Call
from app.models.coaching_result import CoachingResult
from app.models.transcript import Transcript
from app.services import analytics

client = TestClient(app)


def _seed_scored_call(db, workspace, user):
    call = Call(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        rep_id=user.id,
        source="manual_upload",
        recording_url=f"{uuid.uuid4()}.mp3",
        call_date=datetime.now(timezone.utc).replace(tzinfo=None),
        duration_seconds=600,
        call_type="discovery",
        status="done",
    )
    db.add(call)
    transcript = Transcript(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        call_id=call.id,
        language="de",
        full_text="Guten Tag, hier ist Max von Numi.",
        segments=[
            {
                "start": 0.0,
                "end": 6.0,
                "text": "Guten Tag, hier ist Max von Numi.",
                "speaker": "rep",
            }
        ],
    )
    db.add(transcript)
    coaching = CoachingResult(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        call_id=call.id,
        overall_score=70,
        summary="v1 summary",
        strengths=[],
        improvements=[],
        objection_handling_score=70,
        discovery_score=70,
        issue_tags=[],
    )
    db.add(coaching)
    db.flush()
    return call


@pytest.fixture()
def first_view_env(auth_seed, db_session, monkeypatch):
    """Member auth on a workspace that has never viewed coaching."""
    workspace, user, _ = auth_seed
    assert workspace.first_coaching_viewed_at is None
    # first_call_at set => the was_first branch also runs
    # check_and_fire_activated's second commit (the other expire site).
    workspace.first_call_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.flush()

    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        analytics,
        "capture",
        lambda event, **props: events.append((event, props)),
    )

    principal = Principal(
        user_id=user.id,
        workspace_id=workspace.id,
        role="rep",
        session_id=uuid.uuid4(),
    )
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_principal] = lambda: principal
    yield workspace, user, events
    app.dependency_overrides.pop(get_principal, None)
    app.dependency_overrides.pop(get_db, None)


def test_first_coaching_view_returns_200_and_stamps_flag(
    db_session, first_view_env
):
    workspace, user, events = first_view_env
    # The endpoint's mid-request commit expires this test-side Call too
    # (shared session); grab the id before the request so the assertions
    # below don't themselves lazy-refresh a scoped row.
    call_id = str(_seed_scored_call(db_session, workspace, user).id)

    resp = client.get(f"/calls/{call_id}")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["call_id"] == call_id
    assert body["coaching"]["overall_score"] == 70
    assert body["transcript"]["language"] == "de"

    # First-view transition happened and the event carries first_view=True.
    db_session.refresh(workspace)
    assert workspace.first_coaching_viewed_at is not None
    viewed = [e for e in events if e[0] == "coaching_result_viewed"]
    assert len(viewed) == 1
    assert viewed[0][1]["first_view"] is True

    # first_call_at + first_coaching_viewed_at => activated fired too.
    assert workspace.activated_at is not None
    assert [e[0] for e in events].count("activated") == 1


def test_second_view_is_idempotent(db_session, first_view_env):
    workspace, user, events = first_view_env
    call_id = str(_seed_scored_call(db_session, workspace, user).id)

    assert client.get(f"/calls/{call_id}").status_code == 200
    resp = client.get(f"/calls/{call_id}")

    assert resp.status_code == 200
    viewed = [e for e in events if e[0] == "coaching_result_viewed"]
    assert len(viewed) == 2
    assert viewed[1][1]["first_view"] is False
    assert [e[0] for e in events].count("activated") == 1
