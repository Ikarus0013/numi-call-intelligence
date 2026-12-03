"""Unit tests for the CRM happy-ears delta engine (NUM-858, C9).

Covers:
- Deterministic pre-filter (candidate event selection)
- Grounding check: LLM-returned quotes not in the timeline are dropped
- Empty timeline and empty CRM field edge cases
- Output schema version pin
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.coaching_v2.crm_delta import (
    DELTA_VERSION,
    _build_fields_block,
    _candidate_events,
    _empty_delta,
    _is_substring_of_any,
    _known_quote_set,
    compute_happy_ears_delta,
)
from app.services.hubspot_adapter import CRMDeal


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

_SEEDED_FLAT: list[dict[str, Any]] = [
    {
        "event_id": "claim-001",
        "event_type": "claim",
        "verbatim_quote": "Wir haben das Budget noch nicht final genehmigt.",
        "timestamp_seconds": 120,
    },
    {
        "event_id": "commitment-001",
        "event_type": "commitment",
        "verbatim_quote": "Ich bestätige, dass wir Q3 als Zieldatum haben.",
        "timestamp_seconds": 310,
    },
    {
        "event_id": "buying_signal-001",
        "event_type": "buying_signal",
        "verbatim_quote": "Das klingt sehr interessant.",
        "timestamp_seconds": 200,
    },
]

_SEEDED_TIMELINE: dict[str, Any] = {"version": 1, "flat": _SEEDED_FLAT}

_SEEDED_DEAL = CRMDeal(
    deal_id="DEAL-TEST-001",
    engagement_id="ENG-TEST-001",
    deal_stage="verbal_commitment",
    amount="48000",
    close_date="2026-09-30",
    notes=["Buyer verbally committed on 2026-05-10."],
)


# ---------------------------------------------------------------------------
# Deterministic helpers
# ---------------------------------------------------------------------------


def test_candidate_events_filters_to_relevant_types():
    flat = [
        {"event_id": "q-001", "event_type": "question", "verbatim_quote": "Was ist Ihr Budget?"},
        {"event_id": "c-001", "event_type": "claim", "verbatim_quote": "Kein Budget genehmigt."},
    ]
    candidates = _candidate_events(flat)
    types = {ev["event_type"] for ev in candidates}
    assert "question" not in types
    assert "claim" in types


def test_candidate_events_requires_verbatim_quote():
    flat = [
        {"event_id": "c-001", "event_type": "claim", "verbatim_quote": ""},
        {"event_id": "c-002", "event_type": "claim"},
        {"event_id": "c-003", "event_type": "commitment", "verbatim_quote": "Okay."},
    ]
    candidates = _candidate_events(flat)
    assert len(candidates) == 1
    assert candidates[0]["event_id"] == "c-003"


def test_known_quote_set_extracts_all_quotes():
    quotes = _known_quote_set(_SEEDED_FLAT)
    assert "Wir haben das Budget noch nicht final genehmigt." in quotes
    assert "Ich bestätige, dass wir Q3 als Zieldatum haben." in quotes


def test_is_substring_of_any_true():
    haystack = {"Wir haben kein Budget.", "Q3 Zieldatum bestätigt."}
    assert _is_substring_of_any("kein Budget", haystack) is True


def test_is_substring_of_any_false():
    haystack = {"Wir haben kein Budget.", "Q3 Zieldatum bestätigt."}
    assert _is_substring_of_any("Q4 Zieldatum", haystack) is False


def test_is_substring_of_any_empty_needle():
    assert _is_substring_of_any("", {"something"}) is False
    assert _is_substring_of_any("   ", {"something"}) is False


def test_build_fields_block_extracts_named_deal():
    fields = _build_fields_block(_SEEDED_DEAL)
    field_names = [f for f, _ in fields]
    assert "deal_stage" in field_names
    assert "amount" in field_names
    assert "close_date" in field_names
    assert "note_1" in field_names


def test_build_fields_block_skips_none_fields():
    deal = CRMDeal(deal_id="X", engagement_id="Y", deal_stage="proposal_sent")
    fields = _build_fields_block(deal)
    field_names = [f for f, _ in fields]
    assert "amount" not in field_names
    assert "close_date" not in field_names


def test_empty_delta_shape():
    delta = _empty_delta("DEAL-X", [("deal_stage", "verbal_commitment")], [])
    assert delta["version"] == DELTA_VERSION
    assert delta["discrepancies"] == []
    assert "deal_stage" in delta["consistent_fields"]


# ---------------------------------------------------------------------------
# LLM-driven path (mocked)
# ---------------------------------------------------------------------------


def _make_tool_block(is_discrepant: bool, quote: str = "", event_id: str = "") -> MagicMock:
    block = MagicMock()
    block.type = "tool_use"
    block.name = "check_crm_field"
    block.input = {
        "field": "deal_stage",
        "crm_claim": "verbal_commitment",
        "is_discrepant": is_discrepant,
        "transcript_quote": quote,
        "event_id": event_id,
        "event_type": "claim",
        "discrepancy_type": "contradiction",
        "severity": "high",
    }
    return block


@pytest.mark.asyncio
async def test_compute_happy_ears_delta_discrepancy_detected():
    quote = "Wir haben das Budget noch nicht final genehmigt."
    mock_response = MagicMock()
    mock_response.content = [_make_tool_block(True, quote=quote, event_id="claim-001")]

    with patch(
        "app.services.coaching_v2.crm_delta.chat",
        new=AsyncMock(return_value=mock_response),
    ):
        delta = await compute_happy_ears_delta(_SEEDED_DEAL, _SEEDED_TIMELINE)

    assert delta["version"] == DELTA_VERSION
    assert len(delta["discrepancies"]) == 1
    d = delta["discrepancies"][0]
    assert d["field"] == "deal_stage"
    assert d["crm_claim"] == "verbal_commitment"
    assert quote in d["transcript_quote"]
    assert d["severity"] == "high"


@pytest.mark.asyncio
async def test_compute_happy_ears_delta_consistent_field():
    mock_response = MagicMock()
    block = MagicMock()
    block.type = "tool_use"
    block.name = "check_crm_field"
    block.input = {
        "field": "amount",
        "crm_claim": "48000",
        "is_discrepant": False,
    }
    mock_response.content = [block]

    with patch(
        "app.services.coaching_v2.crm_delta.chat",
        new=AsyncMock(return_value=mock_response),
    ):
        delta = await compute_happy_ears_delta(_SEEDED_DEAL, _SEEDED_TIMELINE)

    assert delta["discrepancies"] == []
    assert "amount" in delta["consistent_fields"]


@pytest.mark.asyncio
async def test_compute_happy_ears_delta_ungrounded_quote_is_stripped():
    """An LLM-invented quote not in the timeline must be dropped (R2-style check)."""
    fabricated_quote = "Wir werden definitiv kaufen — das ist ein Versprechen."
    mock_response = MagicMock()
    mock_response.content = [
        _make_tool_block(True, quote=fabricated_quote, event_id="claim-001")
    ]

    with patch(
        "app.services.coaching_v2.crm_delta.chat",
        new=AsyncMock(return_value=mock_response),
    ):
        delta = await compute_happy_ears_delta(_SEEDED_DEAL, _SEEDED_TIMELINE)

    assert delta["discrepancies"] == []


@pytest.mark.asyncio
async def test_compute_happy_ears_delta_empty_timeline_skips_llm():
    """Empty event timeline should not call the LLM and return a clean empty delta."""
    empty_timeline: dict[str, Any] = {"version": 1, "flat": []}

    with patch(
        "app.services.coaching_v2.crm_delta.chat",
        new=AsyncMock(side_effect=AssertionError("should not be called")),
    ):
        delta = await compute_happy_ears_delta(_SEEDED_DEAL, empty_timeline)

    assert delta["version"] == DELTA_VERSION
    assert delta["discrepancies"] == []


@pytest.mark.asyncio
async def test_compute_happy_ears_delta_empty_crm_fields_skips_llm():
    deal_no_fields = CRMDeal(deal_id="D", engagement_id="E")
    with patch(
        "app.services.coaching_v2.crm_delta.chat",
        new=AsyncMock(side_effect=AssertionError("should not be called")),
    ):
        delta = await compute_happy_ears_delta(deal_no_fields, _SEEDED_TIMELINE)

    assert delta["discrepancies"] == []


@pytest.mark.asyncio
async def test_compute_happy_ears_delta_llm_error_returns_empty_delta():
    """LLM failure must degrade gracefully — never crash the coaching pipeline."""
    with patch(
        "app.services.coaching_v2.crm_delta.chat",
        new=AsyncMock(side_effect=RuntimeError("network error")),
    ):
        delta = await compute_happy_ears_delta(_SEEDED_DEAL, _SEEDED_TIMELINE)

    assert delta["version"] == DELTA_VERSION
    assert delta["discrepancies"] == []
