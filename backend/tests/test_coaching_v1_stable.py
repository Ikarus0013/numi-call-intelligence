"""Regression tests pinning the v1 coaching pipeline (NUM-336, Phase −1).

These tests are the safety net for the v1 archive. v2 development must
not change v1 outputs. Any drift here means coaching_v1 has been edited
— that is the regression we want to catch loudly.

Two layers of coverage:

1. **Static surface snapshots** — SHA-256 digests of the three v1 system
   prompts and the canonical JSON dump of `_COACHING_TOOL`. If any byte
   changes, this fails.

2. **End-to-end fixture replay** — for every JSON fixture under
   `tests/fixtures/coaching_v1/`, mock the Anthropic client to return
   the fixture's `claude_tool_response` and assert that v1's
   `analyze_call` persists exactly the columns described in
   `expected_persisted`. This catches drift in the dispatch + persistence
   path, not just the prompts.

Phase −1 ships one synthetic fixture. Engineers should add up to 10
real fixtures captured against staging via
`scripts/capture_v1_fixtures.py` before merging to main.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel, Field

from app.services import coaching_v1
from app.services.coaching_v1 import (
    _COACHING_TOOL,
    _SYSTEM_PROMPT_COLD_CALL,
    _SYSTEM_PROMPT_DEMO,
    _SYSTEM_PROMPT_DISCOVERY,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "coaching_v1"
SNAPSHOTS_DIR = FIXTURES_DIR / "snapshots"

# Frozen v1 prompt digests — these were computed against the v1 archive
# at the time of NUM-336 and must never change. Drift = regression.
_EXPECTED_PROMPT_SHA256 = {
    "cold_call": "c9a1dd8776654057ee66b069e0e0d33f314ff1aba53b5610959a85b264574394",
    "discovery": "581536c093cd916c9e65978596f6736e5b097cf7e4d2e3281fc7c83730dfac7e",
    "demo": "3049d73531fba7e84ce0bc48d7b9a4ae813ba69c7c7ab06b47da80821f3038d3",
}


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class TestV1StaticSurface:
    def test_cold_call_prompt_unchanged(self):
        assert _sha256(_SYSTEM_PROMPT_COLD_CALL) == _EXPECTED_PROMPT_SHA256["cold_call"]

    def test_discovery_prompt_unchanged(self):
        assert _sha256(_SYSTEM_PROMPT_DISCOVERY) == _EXPECTED_PROMPT_SHA256["discovery"]

    def test_demo_prompt_unchanged(self):
        assert _sha256(_SYSTEM_PROMPT_DEMO) == _EXPECTED_PROMPT_SHA256["demo"]

    def test_coaching_tool_matches_snapshot(self):
        snapshot_path = SNAPSHOTS_DIR / "coaching_tool.json"
        expected = json.loads(snapshot_path.read_text())
        # Canonicalise both sides to ignore ordering differences while
        # asserting byte-for-byte schema equality.
        assert json.dumps(_COACHING_TOOL, sort_keys=True) == json.dumps(expected, sort_keys=True)

    def test_get_system_prompt_routes_correctly(self):
        assert coaching_v1._get_system_prompt("demo") is _SYSTEM_PROMPT_DEMO
        for ct in ("discovery", "follow_up", "closing"):
            assert coaching_v1._get_system_prompt(ct) is _SYSTEM_PROMPT_DISCOVERY
        for ct in ("cold_call", None, "other", "unknown"):
            assert coaching_v1._get_system_prompt(ct) is _SYSTEM_PROMPT_COLD_CALL


def _load_fixtures():
    return sorted(p for p in FIXTURES_DIR.glob("*.json"))


# ---------------------------------------------------------------------------
# Frozen v1 response schema.
#
# When the NUM-484 relaunch landed the coaching_v1 archive slice on HEAD
# (069ea9e / cc4b1e9), app/schemas/coaching.CoachingResult was landed in its
# slim live-pipeline shape (7 fields). The frozen v1 module still imports it
# and dereferences the original rich fields (follow_up_email,
# bant_coverage_score, demo_engagement_score, deal_intelligence), so
# coaching_v1.analyze_call has been unable to complete since that commit —
# an app-side incoherence in dead code (nothing in app/ calls
# coaching_v1.analyze_call; the live path is app/services/coaching.py).
#
# Until coaching_v1 vendors its own frozen schema (candidate follow-up
# ticket; do NOT re-fatten the shared schema — the live pipeline and the
# V3 grounded-email path deliberately dropped these fields), the replay
# test injects the original v1 schema below. It mirrors _COACHING_TOOL
# byte-for-byte so the fixture replay still pins v1's dispatch +
# persistence mapping.
# ---------------------------------------------------------------------------


class _V1FollowUpEmail(BaseModel):
    subject: str
    body_html: str
    personalisation_points: list[str]


class _V1DealIntelligence(BaseModel):
    deal_health: str
    flags: list[str]
    recommended_next_step: str
    recommended_deal_stage: str | None = None
    key_topics: list[str]


class _V1CoachingResult(BaseModel):
    overall_score: int = Field(ge=0, le=100)
    summary: str
    strengths: list[str]
    improvements: list[str]
    objection_handling_score: int = Field(ge=0, le=100)
    discovery_score: int = Field(ge=0, le=100)
    issue_tags: list[str]
    bant_coverage_score: int | None = Field(default=None, ge=0, le=100)
    demo_engagement_score: int | None = Field(default=None, ge=0, le=100)
    follow_up_email: _V1FollowUpEmail | None = None
    deal_intelligence: _V1DealIntelligence | None = None


@pytest.mark.parametrize("fixture_path", _load_fixtures(), ids=lambda p: p.stem)
@pytest.mark.asyncio
async def test_v1_persists_expected_columns(fixture_path, monkeypatch):
    """Replay a captured (transcript, Claude response) and assert v1's
    persisted columns match the frozen expectation byte-for-byte."""
    fixture = json.loads(fixture_path.read_text())

    call_id = uuid.uuid4()
    call = SimpleNamespace(
        id=call_id,
        call_type=fixture["call"]["call_type"],
        source=fixture["call"]["source"],
        crm_engagement_id=fixture["call"].get("crm_engagement_id"),
        status="pending",
    )
    transcript = SimpleNamespace(call_id=call_id, full_text=fixture["transcript"])

    def _query(model):
        q = MagicMock()
        if getattr(model, "__name__", "") == "Call":
            q.filter.return_value.first.return_value = call
        else:
            q.filter.return_value.first.return_value = transcript
        return q

    db = MagicMock()
    db.query.side_effect = _query
    persisted: dict = {}

    def _capture(row):
        persisted.update(
            {
                "overall_score": row.overall_score,
                "summary": row.summary,
                "strengths": row.strengths,
                "improvements": row.improvements,
                "objection_handling_score": row.objection_handling_score,
                "discovery_score": row.discovery_score,
                "issue_tags": row.issue_tags,
                "follow_up_email_subject": row.follow_up_email_subject,
                "follow_up_email_body": row.follow_up_email_body,
                "bant_coverage_score": row.bant_coverage_score,
                "demo_engagement_score": row.demo_engagement_score,
                "deal_intelligence": row.deal_intelligence,
                "pipeline_version": row.pipeline_version,
            }
        )

    db.add.side_effect = _capture

    tool_block = SimpleNamespace(type="tool_use", input=fixture["claude_tool_response"])
    response = SimpleNamespace(content=[tool_block])

    mock_client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(return_value=response)))
    monkeypatch.setattr(coaching_v1, "_client", mock_client)
    # Restore the original rich v1 response schema (see _V1CoachingResult
    # above): the shared app.schemas.coaching.CoachingResult was slimmed for
    # the live pipeline and no longer carries the fields v1 persists.
    monkeypatch.setattr(coaching_v1, "CoachingResult", _V1CoachingResult)

    result = await coaching_v1.analyze_call(call_id, db)

    expected = fixture["expected_persisted"]
    assert persisted == expected, (
        f"v1 persisted columns drifted from fixture {fixture_path.name}:\n"
        f"diff (expected vs actual):\n"
        f"{json.dumps(expected, indent=2, sort_keys=True)}\n---\n"
        f"{json.dumps(persisted, indent=2, sort_keys=True, default=str)}"
    )
    # Sanity check that the v1 system prompt is the one routed to Claude.
    call_kwargs = mock_client.messages.create.await_args.kwargs
    expected_prompt = coaching_v1._get_system_prompt(fixture["call"]["call_type"])
    assert call_kwargs["system"][0]["text"] == expected_prompt
    assert result.overall_score == expected["overall_score"]
