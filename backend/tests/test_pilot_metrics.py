"""Tests for the pilot observability metrics endpoint (NUM-1329).

Exercises the `/meetings-metrics` aggregation end-to-end against a real DB:
manager gating, workspace scoping (a sibling workspace's meetings never leak
in), the sample-meeting exclusion, and the outcome/language/failure rollups.
The pipeline itself is not run — meetings are seeded directly in the terminal
states the dashboard reports on.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.pilot_metrics import router as pilot_router
from app.core.auth import get_principal
from app.core.database import SessionLocal, get_db
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.meeting import Meeting
from app.models.workspace import Workspace


def _new_workspace(db) -> Workspace:
    ws = Workspace(
        id=uuid.uuid4(),
        name="Metrics Test WS",
        slug=f"pm-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
        consent_copy_version="2026-05-v1",
    )
    db.add(ws)
    return ws


def _add_meeting(
    db,
    workspace_id,
    *,
    status="done",
    language="en",
    created_at=None,
    processed_at=None,
    diarization_degraded=False,
    error_reason=None,
    is_sample=False,
):
    m = Meeting(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        title="Sync",
        recording_key="meetings/x.m4a",
        status=status,
        language_detected=language,
        diarization_degraded=diarization_degraded,
        error_reason=error_reason,
        is_sample=is_sample,
    )
    db.add(m)
    db.flush()
    # created_at/processed_at have DB defaults / are set by the pipeline; force
    # them here so the window + latency math is deterministic.
    if created_at is not None:
        # `meetings.created_at` is a naive TIMESTAMP (no tz). In prod the DB
        # server-default `now()` writes the container clock (UTC) as a naive
        # value; mirror that here by stripping tzinfo so the write is verbatim
        # and the latency delta doesn't depend on the local Postgres session tz.
        m.created_at = created_at.replace(tzinfo=None)
    if processed_at is not None:
        # `processed_at` is TIMESTAMPTZ — keep it tz-aware (absolute instant).
        m.processed_at = processed_at
    return m


@pytest.fixture()
def seeded():
    db = SessionLocal()
    ws_ids: list = []
    try:
        with with_unscoped():
            ws_a = _new_workspace(db)
            ws_b = _new_workspace(db)
            db.flush()
            now = datetime.now(timezone.utc)
            # ws_a: 2 done (one degraded), 1 error, 1 no_speech, 1 sample (excluded)
            _add_meeting(
                db, ws_a.id, status="done", language="en",
                created_at=now - timedelta(hours=1),
                processed_at=now - timedelta(hours=1) + timedelta(seconds=40),
            )
            _add_meeting(
                db, ws_a.id, status="done", language="nl",
                created_at=now - timedelta(hours=2),
                processed_at=now - timedelta(hours=2) + timedelta(seconds=120),
                diarization_degraded=True,
            )
            _add_meeting(
                db, ws_a.id, status="error", language="de",
                created_at=now - timedelta(hours=3), error_reason="LLM timeout",
            )
            _add_meeting(
                db, ws_a.id, status="no_speech", language="en",
                created_at=now - timedelta(hours=4), error_reason="No speech detected",
            )
            _add_meeting(
                db, ws_a.id, status="done", language="en",
                created_at=now - timedelta(hours=5), is_sample=True,
            )
            # A meeting older than the default window — must be excluded.
            _add_meeting(
                db, ws_a.id, status="done", language="fr",
                created_at=now - timedelta(days=40),
            )
            # ws_b: one meeting that must NOT leak into ws_a's metrics.
            _add_meeting(db, ws_b.id, status="error", language="en",
                         created_at=now - timedelta(hours=1))
            db.commit()
            ws_ids = [ws_a.id, ws_b.id]
            yield {"ws_a": ws_a.id, "ws_b": ws_b.id}
    finally:
        cleanup = SessionLocal()
        try:
            with with_unscoped():
                cleanup.query(Meeting).filter(
                    Meeting.workspace_id.in_(ws_ids)
                ).delete(synchronize_session=False)
                cleanup.commit()
        except Exception:
            cleanup.rollback()
        finally:
            cleanup.close()
        db.close()


def _make_client(workspace_id, role="manager") -> TestClient:
    app = FastAPI()
    app.include_router(pilot_router)

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def _override_principal():
        return Principal(
            user_id=uuid.uuid4(),
            workspace_id=workspace_id,
            role=role,
            session_id=uuid.uuid4(),
        )

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_principal] = _override_principal
    return TestClient(app)


def test_rep_is_forbidden(seeded):
    client = _make_client(seeded["ws_a"], role="rep")
    r = client.get("/meetings-metrics")
    assert r.status_code == 403


def test_manager_sees_workspace_rollup(seeded):
    client = _make_client(seeded["ws_a"], role="manager")
    r = client.get("/meetings-metrics")
    assert r.status_code == 200
    data = r.json()

    # 4 real terminal meetings in-window (sample + 40-day-old excluded).
    assert data["totals"]["meetings"] == 4
    assert data["totals"]["terminal"] == 4
    assert data["totals"]["failures"] == 2  # error + no_speech
    assert data["totals"]["diarization_degraded"] == 1
    assert data["totals"]["failure_rate"] == 0.5

    assert data["status_breakdown"]["done"] == 2
    assert data["status_breakdown"]["error"] == 1
    assert data["status_breakdown"]["no_speech"] == 1

    # Language mix over the 4 in-window meetings (2 en, 1 nl, 1 de). fr is old.
    assert data["language_mix"]["en"] == 2
    assert data["language_mix"]["nl"] == 1
    assert "fr" not in data["language_mix"]

    # Latency computed only from the 2 done meetings (40s, 120s).
    assert data["latency_seconds"]["count"] == 2
    assert data["latency_seconds"]["max"] == 120.0

    # Recent failures surfaced with their reasons.
    reasons = {f["error_reason"] for f in data["recent_failures"]}
    assert "LLM timeout" in reasons
    assert len(data["recent_failures"]) == 2


def test_workspace_scoping_isolates(seeded):
    # ws_b has 1 error meeting; ws_a must not see it in its failure count.
    client = _make_client(seeded["ws_b"], role="owner")
    r = client.get("/meetings-metrics")
    assert r.status_code == 200
    assert r.json()["totals"]["meetings"] == 1


def test_window_param_widens(seeded):
    client = _make_client(seeded["ws_a"], role="manager")
    r = client.get("/meetings-metrics", params={"days": 60})
    assert r.status_code == 200
    # Now the 40-day-old fr meeting is included → 5 real meetings.
    assert r.json()["totals"]["meetings"] == 5
    assert r.json()["language_mix"]["fr"] == 1
