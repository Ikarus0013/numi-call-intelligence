"""NUM-864: C9 wired into run_v2_shadow + exposed on the calls API.

Pipeline-level test: a call with a sandbox engagement id ends its shadow
run with crm_snapshot, happy_ears_delta, and grounded_follow_up_email
populated (every LLM mocked at the Anthropic-client seam so the real
grounding/stripping code paths run). Plus API serialization coverage for
the two new passthrough keys.

Real-Postgres integration tests (conftest ``db_session``) with auth
stubbed via dependency override, same pattern as test_triage_api.py.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.auth import get_principal
from app.core.config import settings
from app.core.database import get_db
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.main import app
from app.models.call import Call
from app.models.coaching_result import CoachingResult
from app.models.transcript import Transcript
from app.services import coaching_v2

client = TestClient(app)


# ---------------------------------------------------------------------------
# Seeding helpers
# ---------------------------------------------------------------------------


_SEGMENTS = [
    {"start": 0.0, "end": 6.0, "text": "Guten Tag, hier ist Max von Numi.", "speaker": "rep"},
    {
        "start": 6.5,
        "end": 14.0,
        "text": "Wir haben das Budget noch nicht final genehmigt.",
        "speaker": "prospect",
    },
    {
        "start": 14.5,
        "end": 20.0,
        "text": "Verstanden, dann halten wir Q3 als Zieldatum fest.",
        "speaker": "rep",
    },
]

# Extractor payload (mock LLM output): one claim contradicting the sandbox
# deal's "verbal_commitment" stage, one commitment. build_event_timeline
# (real) turns this into the flat view with `type` keys — the shape every
# production timeline has.
_EXTRACTED = {
    "claims": [
        {
            "event_id": "cl_001",
            "timestamp_seconds": 6.5,
            "verbatim_quote": "Wir haben das Budget noch nicht final genehmigt.",
            "speaker": "prospect",
        }
    ],
    "commitments": [
        {
            "event_id": "com_001",
            "timestamp_seconds": 14.5,
            "verbatim_quote": "dann halten wir Q3 als Zieldatum fest",
            "speaker": "rep",
        }
    ],
}


def _seed_call(db, workspace, user, *, engagement_id=None):
    call = Call(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        rep_id=user.id,
        source="hubspot" if engagement_id else "manual_upload",
        recording_url=f"{uuid.uuid4()}.mp3",
        call_date=datetime.now(timezone.utc).replace(tzinfo=None),
        duration_seconds=600,
        call_type="discovery",
        status="done",
        crm_engagement_id=engagement_id,
    )
    db.add(call)
    db.flush()
    return call


def _seed_transcript(db, workspace, call):
    transcript = Transcript(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        call_id=call.id,
        language="de",
        full_text=" ".join(seg["text"] for seg in _SEGMENTS),
        segments=_SEGMENTS,
    )
    db.add(transcript)
    db.flush()
    return transcript


def _seed_coaching(db, workspace, call, **extra):
    row = CoachingResult(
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
        **extra,
    )
    db.add(row)
    db.flush()
    return row


# ---------------------------------------------------------------------------
# LLM mocks (Anthropic-client seam)
# ---------------------------------------------------------------------------


def _tool_block(name: str, payload: dict[str, Any]) -> MagicMock:
    block = MagicMock()
    block.type = "tool_use"
    block.name = name
    block.input = payload
    return block


def _crm_delta_response() -> MagicMock:
    """One grounded discrepancy + one consistent field."""
    response = MagicMock()
    response.content = [
        _tool_block(
            "check_crm_field",
            {
                "field": "deal_stage",
                "crm_claim": "verbal_commitment",
                "is_discrepant": True,
                "transcript_quote": "Budget noch nicht final genehmigt",
                "event_id": "cl_001",
                "event_type": "claim",
                "discrepancy_type": "contradiction",
                "severity": "high",
            },
        ),
        _tool_block(
            "check_crm_field",
            {"field": "amount", "crm_claim": "48000", "is_discrepant": False},
        ),
    ]
    return response


def _grounded_email_response() -> MagicMock:
    """One grounded citation + one ungrounded (must be stripped)."""
    response = MagicMock()
    response.content = [
        _tool_block(
            "draft_email",
            {
                "subject": "Nächste Schritte nach unserem Gespräch",
                "body": "Hallo,\n\nwie besprochen halten wir Q3 als Zieldatum fest.\n\nViele Grüße",
                "citations": [
                    {"claim_summary": "Q3 als Zieldatum", "event_id": "com_001"},
                    {"claim_summary": "erfundener Anspruch", "event_id": "ev-does-not-exist"},
                ],
            },
        )
    ]
    return response


@pytest.fixture()
def shadow_env(db_session, monkeypatch):
    """Route run_v2_shadow onto the test session and mock every LLM seam."""

    class _SessionCtx:
        def __enter__(self):
            return db_session

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(coaching_v2, "SessionLocal", lambda: _SessionCtx())

    # Sandbox CRM mode: empty token routes the adapter to seeded fixtures.
    monkeypatch.setattr(settings, "hubspot_private_app_token", "")

    # Deterministic stand-ins for the heavy / LLM layers above C9.
    monkeypatch.setattr(
        coaching_v2.diarization, "diarize_segments", lambda url, segs: segs
    )
    monkeypatch.setattr(
        coaching_v2, "extract_events", AsyncMock(return_value=_EXTRACTED)
    )
    monkeypatch.setattr(coaching_v2, "rate_rubric", AsyncMock(return_value=None))

    # C9 LLM seams: real compute_happy_ears_delta / draft_grounded_email
    # run, only the Anthropic call is mocked.
    from app.services.coaching_v2 import crm_delta, grounded_email

    # NUM-1046: each module owns its own `chat` binding (central LLM wrapper),
    # so the two call sites are patched independently.
    monkeypatch.setattr(
        crm_delta, "chat", AsyncMock(return_value=_crm_delta_response())
    )
    monkeypatch.setattr(
        grounded_email, "chat", AsyncMock(return_value=_grounded_email_response())
    )


# ---------------------------------------------------------------------------
# Pipeline-level tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_shadow_run_populates_all_three_c9_columns(
    db_session, auth_seed, shadow_env
):
    workspace, user, _ = auth_seed
    call = _seed_call(db_session, workspace, user, engagement_id="ENG-ACME-001")
    _seed_transcript(db_session, workspace, call)
    coaching = _seed_coaching(db_session, workspace, call)

    with with_unscoped():
        await coaching_v2.run_v2_shadow(call.id)
        db_session.refresh(coaching)

    # crm_snapshot: the sandbox deal for ENG-ACME-001, as a plain dict.
    assert coaching.crm_snapshot is not None
    assert coaching.crm_snapshot["deal_id"] == "DEAL-ACME-9001"
    assert coaching.crm_snapshot["engagement_id"] == "ENG-ACME-001"

    # happy_ears_delta: the grounded discrepancy survived, quote intact.
    assert coaching.happy_ears_delta is not None
    assert coaching.happy_ears_delta["deal_id"] == "DEAL-ACME-9001"
    discrepancies = coaching.happy_ears_delta["discrepancies"]
    assert len(discrepancies) == 1
    assert discrepancies[0]["field"] == "deal_stage"
    assert "Budget noch nicht final genehmigt" in discrepancies[0]["transcript_quote"]
    assert "amount" in coaching.happy_ears_delta["consistent_fields"]

    # grounded_follow_up_email: draft persisted, ungrounded citation stripped.
    email = coaching.grounded_follow_up_email
    assert email is not None
    assert email["subject"]
    assert email["body"]
    assert [c["event_id"] for c in email["citations"]] == ["com_001"]
    assert email["uncited_claim_count"] == 0

    # V1 follow-up email columns untouched.
    assert coaching.follow_up_email_subject is None
    assert coaching.follow_up_email_body is None

    # Sanity: the upstream shadow layers persisted too.
    assert coaching.metrics is not None
    assert coaching.event_timeline is not None


@pytest.mark.asyncio
async def test_shadow_run_without_engagement_mapping_skips_crm_keeps_email(
    db_session, auth_seed, shadow_env
):
    workspace, user, _ = auth_seed
    call = _seed_call(db_session, workspace, user, engagement_id=None)
    _seed_transcript(db_session, workspace, call)
    coaching = _seed_coaching(db_session, workspace, call)

    with with_unscoped():
        await coaching_v2.run_v2_shadow(call.id)
        db_session.refresh(coaching)
    assert coaching.crm_snapshot is None
    assert coaching.happy_ears_delta is None
    # No CRM linkage still gets a grounded draft.
    assert coaching.grounded_follow_up_email is not None
    assert coaching.grounded_follow_up_email["body"]


@pytest.mark.asyncio
async def test_shadow_run_unknown_engagement_leaves_crm_columns_null(
    db_session, auth_seed, shadow_env
):
    """Sandbox miss == live 'no deal associated': skip + log, never fail."""
    workspace, user, _ = auth_seed
    call = _seed_call(db_session, workspace, user, engagement_id="ENG-UNKNOWN-999")
    _seed_transcript(db_session, workspace, call)
    coaching = _seed_coaching(db_session, workspace, call)

    with with_unscoped():
        await coaching_v2.run_v2_shadow(call.id)
        db_session.refresh(coaching)
    assert coaching.crm_snapshot is None
    assert coaching.happy_ears_delta is None
    assert coaching.grounded_follow_up_email is not None


# ---------------------------------------------------------------------------
# API serialization
# ---------------------------------------------------------------------------


@pytest.fixture()
def api_db(db_session):
    app.dependency_overrides[get_db] = lambda: db_session
    yield db_session
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture()
def as_member(auth_seed, api_db):
    workspace, user, _ = auth_seed
    # Pre-stamp the activation flag so the first-view path (commits +
    # analytics) stays out of these tests — they cover C9 serialization,
    # not activation. The first-view 500 this originally worked around
    # is fixed in NUM-865 (test_calls_first_view_activation.py).
    workspace.first_coaching_viewed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    api_db.flush()
    principal = Principal(
        user_id=user.id,
        workspace_id=workspace.id,
        role="rep",
        session_id=uuid.uuid4(),
    )
    app.dependency_overrides[get_principal] = lambda: principal
    yield workspace, user
    app.dependency_overrides.pop(get_principal, None)


_DELTA_FIXTURE = {
    "version": 1,
    "deal_id": "DEAL-ACME-9001",
    "discrepancies": [
        {
            "field": "deal_stage",
            "crm_claim": "verbal_commitment",
            "transcript_quote": "Wir haben das Budget noch nicht final genehmigt.",
            "event_id": "cl_001",
            "event_type": "claim",
            "discrepancy_type": "contradiction",
            "severity": "high",
        }
    ],
    "consistent_fields": ["amount"],
    "skipped_fields": [],
}

_EMAIL_FIXTURE = {
    "version": 1,
    "subject": "Nächste Schritte",
    "body": "Hallo,\n\nwie besprochen...",
    "citations": [{"claim_summary": "Q3 Zieldatum", "event_id": "com_001"}],
    "uncited_claim_count": 0,
}


def test_call_detail_exposes_c9_fields(api_db, as_member):
    workspace, user = as_member
    call = _seed_call(api_db, workspace, user, engagement_id="ENG-ACME-001")
    _seed_coaching(
        api_db,
        workspace,
        call,
        crm_snapshot={"deal_id": "DEAL-ACME-9001"},
        happy_ears_delta=_DELTA_FIXTURE,
        grounded_follow_up_email=_EMAIL_FIXTURE,
    )

    resp = client.get(f"/calls/{call.id}")
    assert resp.status_code == 200
    body = resp.json()

    assert body["happy_ears_delta"] == _DELTA_FIXTURE
    assert body["grounded_follow_up_email"] == _EMAIL_FIXTURE
    # Raw CRM dump stays server-side.
    assert "crm_snapshot" not in body
    # V1 follow-up email shape untouched (null here — none was seeded).
    assert body["coaching"]["follow_up_email"] is None


def test_call_detail_omits_c9_keys_when_null(api_db, as_member):
    workspace, user = as_member
    call = _seed_call(api_db, workspace, user)
    _seed_coaching(api_db, workspace, call)

    resp = client.get(f"/calls/{call.id}")
    assert resp.status_code == 200
    body = resp.json()

    assert "happy_ears_delta" not in body
    assert "grounded_follow_up_email" not in body
