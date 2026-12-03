"""NUM-862 (D5/D6/D3): /triage + /calls/{id}/score-context API tests.

Real-Postgres integration tests (conftest ``db_session``) with auth
stubbed via dependency override. Covers the cannot_assess partition
(REFUSED tab rows incl. trust metadata), the manager-only scope rule,
and the score-context read path.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.core.auth import get_principal
from app.core.database import get_db
from app.core.principal import Principal
from app.main import app
from app.models.call import Call
from app.models.coaching_result import CoachingResult
from app.services.coaching_v2.calibration import EVAL_CORPUS_SCORES

client = TestClient(app)


@pytest.fixture()
def api_db(db_session):
    app.dependency_overrides[get_db] = lambda: db_session
    yield db_session
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture()
def as_role(auth_seed):
    """Returns a setter that stubs the caller's role in the seeded workspace."""
    workspace, user, _ = auth_seed

    def _set(role: str):
        principal = Principal(
            user_id=user.id,
            workspace_id=workspace.id,
            role=role,
            session_id=uuid.uuid4(),
        )
        app.dependency_overrides[get_principal] = lambda: principal

    yield _set
    app.dependency_overrides.pop(get_principal, None)


def _seed_call(db, workspace, user, *, verdict, metadata=None, days_ago=1):
    call = Call(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        rep_id=user.id,
        source="manual_upload",
        call_date=(datetime.now(timezone.utc) - timedelta(days=days_ago)).replace(tzinfo=None),
        duration_seconds=600,
        prospect_type="enterprise",
        status="done",
        classified_call_type="discovery" if verdict == "scorable" else "voicemail",
        call_type_confidence=0.9,
        scorability_verdict=verdict,
        scorability_reason=None if verdict == "scorable" else "voicemail",
        trust_gate_metadata=metadata,
    )
    db.add(call)
    db.flush()
    return call


def _seed_coaching(db, workspace, call, *, overall=40, unresolved_objections=1):
    flat = [
        {
            "type": "objection",
            "event_id": f"obj-{i}",
            "timestamp_seconds": float(i * 10),
            "verbatim_quote": "zu teuer",
            "speaker": "prospect",
            "objection_type": "price",
            "acknowledged_by_rep": True,
            "addressed": True,
            "resolved": False,
        }
        for i in range(1, unresolved_objections + 1)
    ]
    row = CoachingResult(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        call_id=call.id,
        overall_score=overall,
        summary="s",
        strengths=[],
        improvements=[],
        objection_handling_score=overall,
        discovery_score=overall,
        issue_tags=[],
        event_timeline={"version": 2, "events_by_type": {}, "flat": flat},
        rubrics={
            "version": 2,
            "template_id": "generic_discovery",
            "pack_name": "Generic Discovery",
            "pack_version": 1,
            "items": [],
            "assessments": [],
            "scores": {"overall": overall},
        },
        critic_deltas={
            "version": 1,
            "model": "test",
            "verdicts": [],
            "stats": {"downgrade_count": 0},
        },
        pipeline_version="v2-shadow",
    )
    db.add(row)
    db.flush()
    return row


_GATE_METADATA = {
    "duration_seconds": 32.0,
    "language_detected": "de",
    "asr_mean_confidence": 0.91,
    "prospect_talk_seconds": 0.0,
    "speaker_count": 1,
    "call_type": "voicemail",
    "all_speakers_same_company": False,
    "gates_skipped": [],
}


def test_triage_requires_manager(api_db, auth_seed, as_role):
    as_role("rep")
    resp = client.get("/triage")
    assert resp.status_code == 403


def test_triage_rejects_malformed_window(api_db, auth_seed, as_role):
    as_role("manager")
    assert client.get("/triage", params={"window": "7"}).status_code == 422
    assert client.get("/triage", params={"window": "0d"}).status_code == 422
    assert client.get("/triage", params={"window": "-3d"}).status_code == 422


def test_triage_partitions_refused_and_ranked(api_db, auth_seed, as_role):
    workspace, user, _ = auth_seed
    as_role("manager")

    refused_call = _seed_call(
        api_db, workspace, user, verdict="cannot_assess", metadata=_GATE_METADATA
    )
    scored_call = _seed_call(api_db, workspace, user, verdict="scorable")
    _seed_coaching(api_db, workspace, scored_call, overall=40, unresolved_objections=2)
    # A call with no coaching row has no ranking inputs — not a candidate.
    _seed_call(api_db, workspace, user, verdict="scorable")
    # Outside the window — invisible entirely.
    old = _seed_call(api_db, workspace, user, verdict="scorable", days_ago=30)
    _seed_coaching(api_db, workspace, old)

    resp = client.get("/triage", params={"window": "7d"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["window"] == "7d"

    assert [r["call_id"] for r in body["rows"]] == [str(scored_call.id)]
    row = body["rows"][0]
    assert row["rank"] == 1
    assert row["score"] == 40
    assert row["downgrade_count"] == 0
    assert row["reason"]["label"] == "2 ungelöste Einwände"
    assert row["reason"]["event_id"] == "obj-1"
    assert row["trust"] == {"verdict": "scorable", "reason": None}
    # Row renders without a second fetch: call meta is inline.
    assert row["rep_name"] == user.name
    assert row["classified_call_type"] == "discovery"
    assert row["duration_seconds"] == 600
    assert row["prospect_type"] == "enterprise"

    assert [r["call_id"] for r in body["refused"]] == [str(refused_call.id)]
    refused_row = body["refused"][0]
    assert refused_row["trust"]["verdict"] == "cannot_assess"
    assert refused_row["trust"]["reason"] == "voicemail"
    # D6: the measured facts the gate refused on.
    assert refused_row["trust"]["metadata"] == _GATE_METADATA


def test_triage_omits_metadata_key_on_pre_migration_refusals(
    api_db, auth_seed, as_role
):
    workspace, user, _ = auth_seed
    as_role("manager")
    _seed_call(api_db, workspace, user, verdict="cannot_assess", metadata=None)

    body = client.get("/triage").json()
    assert "metadata" not in body["refused"][0]["trust"]


def test_score_context_shape_and_rep_scoping(api_db, auth_seed, as_role):
    workspace, user, _ = auth_seed
    call = _seed_call(api_db, workspace, user, verdict="scorable")
    _seed_coaching(api_db, workspace, call, overall=30)

    as_role("rep")
    resp = client.get(f"/calls/{call.id}/score-context")
    assert resp.status_code == 200
    body = resp.json()
    # Single seeded team call < threshold → eval-corpus prior, calibrating.
    assert body["source"] == "eval_corpus"
    assert body["n"] == len(EVAL_CORPUS_SCORES)
    assert body["calibrating"] is True
    assert body["calibrating_message"]
    assert body["percentile"] == round(5 / 9, 3)
    assert body["percentile_label"] == "above average"
    assert len(body["bins"]) == 10
    assert sum(b["count"] for b in body["bins"]) == body["n"]


def test_score_context_rep_cannot_read_other_reps_call(api_db, auth_seed, as_role):
    workspace, user, _ = auth_seed
    other_call = _seed_call(api_db, workspace, user, verdict="scorable")
    other_call.rep_id = None  # belongs to nobody the caller matches
    api_db.flush()

    as_role("rep")
    resp = client.get(f"/calls/{other_call.id}/score-context")
    assert resp.status_code == 403
