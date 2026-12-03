"""Unit tests for the v2 rubric layer (NUM-339, Phase 2).

The rubric layer has two parts that must be tested separately:

1. **Score derivation** is a pure function: given a rubric + assessments,
   it must produce the same numeric scores every time. These tests pin
   weights, n/a exclusion, and the dimension partitioning.

2. **Rater sanitization** enforces the cross-field invariants that JSON
   schema cannot express: a yes/partial assessment without a cited event
   id is a contradiction and must be downgraded. Missing items default to
   `no` so the score derivation stays total.

Network calls to Anthropic are NOT exercised here. `rate_rubric` is
covered by mocking the AsyncAnthropic client.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.services.coaching_v2.rater import (
    _sanitize_assessments,
    derive_scores,
    rate_rubric,
)
from app.services.coaching_v2.rubrics import (
    ALL_ITEMS,
    DEFAULT_TEMPLATE_ID,
    STARTER_TEMPLATES,
    RubricItem,
    get_template,
    item_by_id,
    list_templates,
    select_rubric,
)


# ---- template registry (NUM-431) -------------------------------------


def test_starter_templates_cover_all_four_motions():
    assert set(STARTER_TEMPLATES) == {
        "saas_outbound",
        "agency_discovery",
        "recruiting_outbound",
        "generic_discovery",
    }


def test_every_template_has_5_to_10_items_with_unique_ids():
    for template in STARTER_TEMPLATES.values():
        assert 5 <= len(template.items) <= 10, (
            f"{template.id} should have 5-10 items, got {len(template.items)}"
        )
        ids = [it.id for it in template.items]
        assert len(ids) == len(set(ids)), f"{template.id} has duplicate item ids"


def test_every_template_has_description():
    for template in STARTER_TEMPLATES.values():
        assert template.description.strip(), f"{template.id} missing description"
        assert len(template.description) >= 80, (
            f"{template.id} description should be a real preamble"
        )


def test_get_template_falls_back_to_generic_discovery_for_unknown():
    assert get_template(None).id == DEFAULT_TEMPLATE_ID
    assert get_template("nope").id == DEFAULT_TEMPLATE_ID
    assert get_template("").id == DEFAULT_TEMPLATE_ID
    assert get_template("saas_outbound").id == "saas_outbound"


def test_list_templates_is_stable_order():
    one = [t.id for t in list_templates()]
    two = [t.id for t in list_templates()]
    assert one == two
    assert set(one) == set(STARTER_TEMPLATES)


# ---- rubric selection -------------------------------------------------


def test_select_rubric_returns_template_items_filtered_by_call_type():
    for tid in STARTER_TEMPLATES:
        for call_type in ("cold_call", "discovery", "demo", "follow_up", "closing"):
            items = select_rubric(tid, call_type)
            assert len(items) >= 5, f"{tid}/{call_type} should have at least 5 items"
            assert all(call_type in it.applies_to_call_types for it in items)


def test_select_rubric_falls_back_to_generic_for_unknown_template():
    expected = select_rubric(DEFAULT_TEMPLATE_ID, "discovery")
    assert select_rubric(None, "discovery") == expected
    assert select_rubric("garbage", "discovery") == expected


def test_select_rubric_returns_distinct_items_across_templates():
    saas_ids = {it.id for it in select_rubric("saas_outbound", "discovery")}
    agency_ids = {it.id for it in select_rubric("agency_discovery", "discovery")}
    recruiting_ids = {it.id for it in select_rubric("recruiting_outbound", "discovery")}
    generic_ids = {it.id for it in select_rubric("generic_discovery", "discovery")}
    # Templates are differentiated — each pair has a non-trivial symmetric difference.
    for a, b in (
        (saas_ids, agency_ids),
        (saas_ids, recruiting_ids),
        (agency_ids, recruiting_ids),
        (agency_ids, generic_ids),
    ):
        assert a.symmetric_difference(b), (
            f"templates appear identical: {a} vs {b}"
        )


def test_load_bearing_items_have_good_and_bad_examples():
    # Every weight >= 2 item has both examples — that is the rater's anchor
    # for "what passes" without us shipping per-template demo transcripts.
    missing: list[str] = []
    for template in STARTER_TEMPLATES.values():
        for item in template.items:
            if item.weight >= 2.0:
                if not item.good_example or not item.bad_example:
                    missing.append(f"{template.id}/{item.id}")
    assert not missing, f"load-bearing items missing examples: {missing}"


def test_all_rubric_items_have_unique_ids():
    ids = [it.id for it in ALL_ITEMS]
    assert len(ids) == len(set(ids)), "rubric item ids must be globally unique"


def test_item_by_id_round_trip():
    for it in ALL_ITEMS:
        assert item_by_id(it.id) is it
    assert item_by_id("does_not_exist") is None


# ---- pure score derivation -------------------------------------------


def _items(*specs) -> tuple[RubricItem, ...]:
    """Build a synthetic rubric for testing derivation in isolation."""
    return tuple(
        RubricItem(
            id=f"item_{i}",
            description=f"item {i}",
            dimension=dim,
            weight=w,
            applies_to_call_types=("discovery",),
        )
        for i, (dim, w) in enumerate(specs)
    )


def _assess(item_id: str, assessment: str, cited: list[str] | None = None) -> dict:
    return {
        "item_id": item_id,
        "assessment": assessment,
        "cited_event_ids": cited or [],
        "rationale": "test",
    }


def test_derive_scores_pure_function_returns_same_output_for_same_input():
    items = _items(("discovery", 1.0), ("discovery", 1.0))
    assessments = [_assess("item_0", "yes", ["q_1"]), _assess("item_1", "no")]
    a = derive_scores(items, assessments)
    b = derive_scores(items, assessments)
    assert a == b


def test_derive_scores_weights_yes_partial_no():
    # Two items, both discovery, equal weight. yes + no = 50%.
    items = _items(("discovery", 1.0), ("discovery", 1.0))
    out = derive_scores(items, [_assess("item_0", "yes", ["q_1"]), _assess("item_1", "no")])
    assert out["discovery"] == 50
    assert out["overall"] == 50

    # Partial counts as 0.5.
    out = derive_scores(
        items,
        [_assess("item_0", "partial", ["q_1"]), _assess("item_1", "partial", ["q_2"])],
    )
    assert out["discovery"] == 50


def test_derive_scores_weights_are_respected():
    items = _items(("discovery", 1.0), ("discovery", 3.0))
    # item_0 yes (1pt out of 1), item_1 no (0pt out of 3) → 1/4 = 25%.
    out = derive_scores(items, [_assess("item_0", "yes", ["q_1"]), _assess("item_1", "no")])
    assert out["discovery"] == 25


def test_derive_scores_excludes_na_from_denominator():
    items = _items(("discovery", 1.0), ("discovery", 1.0), ("discovery", 1.0))
    assessments = [
        _assess("item_0", "yes", ["q_1"]),
        _assess("item_1", "yes", ["q_2"]),
        _assess("item_2", "n/a"),
    ]
    # 2 yes out of 2 applicable items = 100%.
    out = derive_scores(items, assessments)
    assert out["discovery"] == 100


def test_derive_scores_returns_none_for_dimension_with_no_items():
    items = _items(("discovery", 1.0), ("discovery", 1.0))
    out = derive_scores(items, [_assess("item_0", "yes", ["q_1"]), _assess("item_1", "no")])
    assert out["objection_handling"] is None
    assert out["bant_coverage"] is None
    assert out["demo_engagement"] is None


def test_derive_scores_returns_none_when_all_items_in_dimension_are_na():
    items = _items(("objection_handling", 1.0), ("objection_handling", 1.0))
    out = derive_scores(items, [_assess("item_0", "n/a"), _assess("item_1", "n/a")])
    assert out["objection_handling"] is None
    assert out["overall"] is None


def test_derive_scores_partitions_by_dimension():
    items = _items(
        ("discovery", 1.0),
        ("discovery", 1.0),
        ("objection_handling", 1.0),
        ("objection_handling", 1.0),
    )
    assessments = [
        _assess("item_0", "yes", ["q_1"]),
        _assess("item_1", "yes", ["q_2"]),
        _assess("item_2", "no"),
        _assess("item_3", "no"),
    ]
    out = derive_scores(items, assessments)
    assert out["discovery"] == 100
    assert out["objection_handling"] == 0
    # Overall mixes both dimensions: 2/4 = 50%.
    assert out["overall"] == 50


# ---- sanitization invariants -----------------------------------------


def _real_items() -> tuple[RubricItem, ...]:
    """Use real rubric items so sanitization runs through item_by_id."""
    return select_rubric(None, "discovery")


def _timeline_with_ids(*ids: str) -> dict:
    return {
        "version": 1,
        "events_by_type": {},
        "flat": [
            {"event_id": eid, "type": "question", "timestamp_seconds": 0.0, "verbatim_quote": "q"}
            for eid in ids
        ],
    }


def test_sanitize_downgrades_yes_without_cited_event():
    items = _real_items()
    first_item_id = items[0].id
    raw = [{"item_id": first_item_id, "assessment": "yes", "cited_event_ids": [], "rationale": "looked good"}]
    out = _sanitize_assessments(raw, items, _timeline_with_ids("q_1"))
    first = next(a for a in out if a["item_id"] == first_item_id)
    assert first["assessment"] == "partial"
    assert first["original_assessment"] == "yes"
    assert "auto-downgraded" in first["rationale"]


def test_sanitize_downgrades_partial_without_cited_event_to_no():
    items = _real_items()
    first_item_id = items[0].id
    raw = [{"item_id": first_item_id, "assessment": "partial", "cited_event_ids": [], "rationale": "kind of"}]
    out = _sanitize_assessments(raw, items, _timeline_with_ids("q_1"))
    first = next(a for a in out if a["item_id"] == first_item_id)
    assert first["assessment"] == "no"
    assert "auto-downgraded" in first["rationale"]


def test_sanitize_drops_unknown_cited_event_ids_and_may_downgrade():
    items = _real_items()
    first_item_id = items[0].id
    raw = [
        {
            "item_id": first_item_id,
            "assessment": "yes",
            "cited_event_ids": ["fabricated_id"],  # not in the timeline
            "rationale": "looked good",
        }
    ]
    out = _sanitize_assessments(raw, items, _timeline_with_ids("q_1"))
    first = next(a for a in out if a["item_id"] == first_item_id)
    # All cited ids were invalid → empty list → yes downgraded to partial.
    assert first["cited_event_ids"] == []
    assert first["assessment"] == "partial"


def test_sanitize_keeps_valid_yes_with_real_citation():
    items = _real_items()
    first_item_id = items[0].id
    raw = [
        {
            "item_id": first_item_id,
            "assessment": "yes",
            "cited_event_ids": ["q_1", "q_2"],
            "rationale": "rep asked 2 open questions",
        }
    ]
    out = _sanitize_assessments(raw, items, _timeline_with_ids("q_1", "q_2", "q_3"))
    first = next(a for a in out if a["item_id"] == first_item_id)
    assert first["assessment"] == "yes"
    assert first["cited_event_ids"] == ["q_1", "q_2"]
    assert first["original_assessment"] == "yes"


def test_sanitize_fills_missing_items_with_no():
    items = _real_items()
    # Return only one assessment; all other items should default to "no".
    raw = [
        {
            "item_id": items[0].id,
            "assessment": "yes",
            "cited_event_ids": ["q_1"],
            "rationale": "ok",
        }
    ]
    out = _sanitize_assessments(raw, items, _timeline_with_ids("q_1"))
    assert len(out) == len(items)
    for entry, item in zip(out, items):
        assert entry["item_id"] == item.id
    # Items beyond the first all default to no.
    for entry in out[1:]:
        assert entry["assessment"] == "no"
        assert "did not return" in entry["rationale"]


def test_sanitize_ignores_unknown_item_ids():
    items = _real_items()
    raw = [{"item_id": "made_up_item", "assessment": "yes", "cited_event_ids": ["q_1"], "rationale": "x"}]
    out = _sanitize_assessments(raw, items, _timeline_with_ids("q_1"))
    # Unknown id dropped; every real item filled with no.
    assert {a["item_id"] for a in out} == {it.id for it in items}
    assert all(a["assessment"] == "no" for a in out)


def test_sanitize_treats_invalid_assessment_value_as_no():
    items = _real_items()
    first_item_id = items[0].id
    raw = [
        {
            "item_id": first_item_id,
            "assessment": "definitely_yes",
            "cited_event_ids": ["q_1"],
            "rationale": "x",
        }
    ]
    out = _sanitize_assessments(raw, items, _timeline_with_ids("q_1"))
    first = next(a for a in out if a["item_id"] == first_item_id)
    assert first["assessment"] == "no"


# ---- rate_rubric end-to-end with mocked anthropic --------------------


@pytest.mark.asyncio
async def test_rate_rubric_returns_full_payload_with_mocked_anthropic():
    items = select_rubric(None, "discovery")
    timeline = _timeline_with_ids("q_1", "q_2", "q_3", "pp_1")

    # Build a tool_use response that marks the first three items yes and
    # the rest no — every yes cites a real event id.
    assessments_payload = []
    for idx, item in enumerate(items):
        if idx < 3:
            assessments_payload.append(
                {
                    "item_id": item.id,
                    "assessment": "yes",
                    "cited_event_ids": ["q_1"],
                    "rationale": "observed",
                }
            )
        else:
            assessments_payload.append(
                {
                    "item_id": item.id,
                    "assessment": "no",
                    "cited_event_ids": [],
                    "rationale": "not observed",
                }
            )

    tool_block = SimpleNamespace(type="tool_use", input={"assessments": assessments_payload})
    fake_response = SimpleNamespace(content=[tool_block])

    with patch(
        "app.services.coaching_v2.rater.chat",
        new=AsyncMock(return_value=fake_response),
    ):
        out = await rate_rubric(call_type="discovery", event_timeline=timeline)

    assert out["version"] == 3
    assert out["template_id"] == DEFAULT_TEMPLATE_ID
    assert out["call_type"] == "discovery"
    assert len(out["items"]) == len(items)
    assert len(out["assessments"]) == len(items)
    # First three are yes, rest are no, score must be deterministic given input.
    scores = out["scores"]
    assert scores["overall"] is not None
    # Re-running derive_scores against the sanitized assessments must yield
    # the same numbers — proves the LLM output is converted to a score via
    # a pure function with no further model calls.
    re_derived = derive_scores(items, out["assessments"])
    assert scores == re_derived


@pytest.mark.asyncio
async def test_rate_rubric_raises_when_no_tool_block():
    timeline = _timeline_with_ids("q_1")
    fake_response = SimpleNamespace(content=[])
    with patch(
        "app.services.coaching_v2.rater.chat",
        new=AsyncMock(return_value=fake_response),
    ):
        with pytest.raises(ValueError, match="no tool_use block"):
            await rate_rubric(call_type="discovery", event_timeline=timeline)


# ---- not_assessable (NUM-850) -----------------------------------------


def test_sanitize_keeps_not_assessable_without_citation():
    # `not_assessable` asserts the ABSENCE of evidence — requiring a
    # citation would force the rater to guess instead of refusing.
    items = _real_items()
    timeline = _timeline_with_ids("q_1")
    raw = [
        {
            "item_id": items[0].id,
            "assessment": "not_assessable",
            "cited_event_ids": [],
            "rationale": "call never reached this phase",
        }
    ]
    out = _sanitize_assessments(raw, items, timeline)
    entry = next(e for e in out if e["item_id"] == items[0].id)
    assert entry["assessment"] == "not_assessable"
    assert entry["original_assessment"] == "not_assessable"


def test_derive_scores_excludes_not_assessable_from_denominator():
    # A refused judgment must not count as a failed one: two yes + one
    # not_assessable scores 100%, not 67%.
    items = _real_items()[:3]
    assessments = [
        {"item_id": items[0].id, "assessment": "yes", "cited_event_ids": ["q_1"]},
        {"item_id": items[1].id, "assessment": "yes", "cited_event_ids": ["q_1"]},
        {"item_id": items[2].id, "assessment": "not_assessable", "cited_event_ids": []},
    ]
    out = derive_scores(items, assessments)
    assert out["overall"] == 100


def test_derive_scores_returns_none_when_all_items_not_assessable():
    # A discovery rubric on a call with zero discovery evidence yields no
    # score at all — None, never a fabricated number.
    items = _real_items()
    assessments = [
        {"item_id": it.id, "assessment": "not_assessable", "cited_event_ids": []}
        for it in items
    ]
    out = derive_scores(items, assessments)
    assert out["overall"] is None


def test_sanitize_stamps_rubric_anchor_on_every_entry():
    # Every assessment must carry the rubric line it was scored against so
    # the audit ledger and UI never re-join against the rubric definition.
    items = _real_items()
    timeline = _timeline_with_ids("q_1")
    raw = [
        {
            "item_id": items[0].id,
            "assessment": "yes",
            "cited_event_ids": ["q_1"],
            "rationale": "observed",
        }
        # All remaining items intentionally omitted.
    ]
    out = _sanitize_assessments(raw, items, timeline)
    anchors = {it.id: it.description for it in items}
    assert len(out) == len(items)
    for entry in out:
        assert entry["rubric_anchor"] == anchors[entry["item_id"]]
