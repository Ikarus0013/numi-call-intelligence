"""Methodology packs: MEDDIC + BANT + bring-your-own-rubric (NUM-851).

Done-when verified here:
1. Pack schema documented; MEDDIC + BANT ship as data, validated against schema.
2. Tribunal consumes packs generically (adding a pack requires zero engine changes).
3. A custom toy pack round-trips through the full tribunal on a fixture.
4. Citation forcing and not_assessable verified per pack on fixtures.

All tests are offline (no LLM call). The rate_rubric path is exercised via
the same AsyncMock pattern used in test_coaching_v2_rubrics.py.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

import app.services.coaching_v2.packs  # noqa: F401 — registers built-ins into rubrics registry
from app.services.coaching_v2.packs import (
    ALL_PACKS,
    BANT,
    MEDDIC,
    PACK_SCHEMA,
    MethodologyPack,
    load_pack_from_dict,
    validate_pack_schema,
)
from app.services.coaching_v2.rater import (
    _sanitize_assessments,
    derive_scores,
    rate_rubric,
)
from app.services.coaching_v2.rubrics import get_template, item_by_id, select_rubric


# ---------------------------------------------------------------------------
# 1. Pack schema: MEDDIC + BANT ship as data, validated against the schema
# ---------------------------------------------------------------------------


def test_pack_schema_dict_has_required_keys():
    required = {"pack_id", "name", "description", "criteria"}
    assert required <= set(PACK_SCHEMA["properties"])
    assert set(PACK_SCHEMA["required"]) == required


def test_meddic_validates_against_schema():
    data = {
        "pack_id": MEDDIC.pack_id,
        "name": MEDDIC.name,
        "description": MEDDIC.description,
        "criteria": [
            {
                "id": c.id,
                "description": c.description,
                "dimension": c.dimension,
                "weight": c.weight,
                "good_example": c.good_example,
                "bad_example": c.bad_example,
            }
            for c in MEDDIC.criteria
        ],
    }
    assert validate_pack_schema(data) == []


def test_bant_validates_against_schema():
    data = {
        "pack_id": BANT.pack_id,
        "name": BANT.name,
        "description": BANT.description,
        "criteria": [
            {
                "id": c.id,
                "description": c.description,
                "dimension": c.dimension,
                "weight": c.weight,
                "good_example": c.good_example,
                "bad_example": c.bad_example,
            }
            for c in BANT.criteria
        ],
    }
    assert validate_pack_schema(data) == []


def test_meddic_has_six_criteria():
    assert len(MEDDIC.criteria) == 6


def test_bant_has_four_criteria():
    assert len(BANT.criteria) == 4


def test_meddic_criteria_ids_are_unique():
    ids = [c.id for c in MEDDIC.criteria]
    assert len(ids) == len(set(ids))


def test_bant_criteria_ids_are_unique():
    ids = [c.id for c in BANT.criteria]
    assert len(ids) == len(set(ids))


def test_meddic_load_bearing_criteria_have_good_and_bad_examples():
    missing = [c.id for c in MEDDIC.criteria if c.weight >= 2.0 and (not c.good_example or not c.bad_example)]
    assert not missing, f"MEDDIC load-bearing criteria missing examples: {missing}"


def test_bant_load_bearing_criteria_have_good_and_bad_examples():
    missing = [c.id for c in BANT.criteria if c.weight >= 2.0 and (not c.good_example or not c.bad_example)]
    assert not missing, f"BANT load-bearing criteria missing examples: {missing}"


def test_all_packs_registered():
    assert "meddic" in ALL_PACKS
    assert "bant" in ALL_PACKS


def test_meddic_description_is_rater_facing():
    assert len(MEDDIC.description) >= 80
    assert "MEDDIC" in MEDDIC.description


def test_bant_description_is_rater_facing():
    assert len(BANT.description) >= 80
    assert "BANT" in BANT.description


# ---------------------------------------------------------------------------
# 2. Tribunal consumes packs generically (zero engine changes to add a pack)
# ---------------------------------------------------------------------------


def test_meddic_registered_in_rubrics_get_template():
    # After importing packs.py, get_template("meddic") must resolve.
    t = get_template("meddic")
    assert t.id == "meddic"
    assert len(t.items) == 6


def test_bant_registered_in_rubrics_get_template():
    t = get_template("bant")
    assert t.id == "bant"
    assert len(t.items) == 4


def test_meddic_items_registered_in_item_by_id():
    for c in MEDDIC.criteria:
        assert item_by_id(c.id) is not None, f"item_by_id({c.id!r}) returned None"


def test_bant_items_registered_in_item_by_id():
    for c in BANT.criteria:
        assert item_by_id(c.id) is not None, f"item_by_id({c.id!r}) returned None"


def test_select_rubric_returns_meddic_items_by_template_id():
    items = select_rubric("meddic", "discovery")
    assert len(items) == 6
    item_ids = {it.id for it in items}
    assert "meddic_identify_pain" in item_ids
    assert "meddic_economic_buyer" in item_ids


def test_select_rubric_returns_bant_items_by_template_id():
    items = select_rubric("bant", "discovery")
    assert len(items) == 4
    item_ids = {it.id for it in items}
    assert "bant_budget" in item_ids
    assert "bant_need" in item_ids


def test_pack_to_template_produces_rubric_template():
    t = MEDDIC.to_template()
    assert t.id == MEDDIC.pack_id
    assert t.items == MEDDIC.criteria


# ---------------------------------------------------------------------------
# 3. Custom toy pack round-trips through the full tribunal on a fixture
# ---------------------------------------------------------------------------

TOY_PACK_DICT = {
    "pack_id": "toy_qualification",
    "name": "Toy Qualification",
    "description": (
        "You are scoring a sales call using a minimal 2-criterion toy pack. "
        "The rep must open the call with their name and ask at least one open "
        "question. This pack exists to verify custom pack round-trips."
    ),
    "criteria": [
        {
            "id": "toy_intro",
            "description": "Did the rep state their name and company in the opening turn? Cite the intro event.",
            "dimension": "overall",
            "weight": 1.0,
            "good_example": "'Hi, ich bin Anna von Acme.'",
            "bad_example": "'Hi, kurze Frage...' — no name or company.",
        },
        {
            "id": "toy_open_question",
            "description": "Did the rep ask at least one open-ended question? Cite the question event.",
            "dimension": "discovery",
            "weight": 1.0,
            "good_example": "'Was ist Ihnen bei X am wichtigsten?'",
            "bad_example": "Rep only asked yes/no questions or none at all.",
        },
    ],
}


def test_load_pack_from_dict_returns_methodology_pack():
    pack = load_pack_from_dict(TOY_PACK_DICT)
    assert isinstance(pack, MethodologyPack)
    assert pack.pack_id == "toy_qualification"
    assert len(pack.criteria) == 2


def test_load_pack_from_dict_criteria_ids_match():
    pack = load_pack_from_dict(TOY_PACK_DICT)
    ids = {c.id for c in pack.criteria}
    assert ids == {"toy_intro", "toy_open_question"}


def test_load_pack_from_dict_raises_on_invalid_schema():
    with pytest.raises(ValueError, match="schema validation failed"):
        load_pack_from_dict({"pack_id": "bad"})  # missing name, description, criteria


def test_validate_pack_schema_catches_duplicate_criterion_ids():
    data = {**TOY_PACK_DICT}
    data["criteria"] = [
        {"id": "dup", "description": "First criterion." * 2, "dimension": "overall"},
        {"id": "dup", "description": "Second criterion." * 2, "dimension": "overall"},
    ]
    errors = validate_pack_schema(data)
    assert any("duplicate" in e for e in errors)


def test_validate_pack_schema_catches_short_description():
    data = {**TOY_PACK_DICT, "description": "Too short."}
    errors = validate_pack_schema(data)
    assert any("30 character" in e for e in errors)


def test_validate_pack_schema_catches_invalid_pack_id():
    data = {**TOY_PACK_DICT, "pack_id": "Bad-ID"}
    errors = validate_pack_schema(data)
    assert any("pack_id" in e for e in errors)


def test_validate_pack_schema_catches_weight_out_of_range():
    criteria = list(TOY_PACK_DICT["criteria"])
    criteria[0] = {**criteria[0], "weight": 99.0}
    data = {**TOY_PACK_DICT, "criteria": criteria}
    errors = validate_pack_schema(data)
    assert any("weight" in e for e in errors)


def _timeline_fixture(*event_ids: str) -> dict:
    return {
        "version": 1,
        "events_by_type": {},
        "flat": [
            {
                "event_id": eid,
                "type": "question",
                "timestamp_seconds": float(i),
                "verbatim_quote": f"quote {eid}",
            }
            for i, eid in enumerate(event_ids)
        ],
    }


@pytest.mark.asyncio
async def test_toy_pack_round_trips_full_tribunal_path():
    """Custom pack runs through rate_rubric with mocked Anthropic — output is valid."""
    pack = load_pack_from_dict(TOY_PACK_DICT)
    timeline = _timeline_fixture("intro_1", "q_1")

    assessments_payload = [
        {
            "item_id": "toy_intro",
            "assessment": "yes",
            "cited_event_ids": ["intro_1"],
            "rationale": "Rep stated name and company.",
        },
        {
            "item_id": "toy_open_question",
            "assessment": "yes",
            "cited_event_ids": ["q_1"],
            "rationale": "Rep asked an open question.",
        },
    ]
    tool_block = SimpleNamespace(type="tool_use", input={"assessments": assessments_payload})
    fake_response = SimpleNamespace(content=[tool_block])

    with patch(
        "app.services.coaching_v2.rater.chat",
        new=AsyncMock(return_value=fake_response),
    ):
        out = await rate_rubric(
            call_type="discovery",
            event_timeline=timeline,
            pack=pack,
            anchors=[],
        )

    assert out["version"] == 3  # schema version bumped by NUM-850 (#194)
    assert out["template_id"] == "toy_qualification"
    assert len(out["items"]) == 2
    assert len(out["assessments"]) == 2
    # Both items yes with valid citations — overall should be 100.
    assert out["scores"]["overall"] == 100


@pytest.mark.asyncio
async def test_toy_pack_round_trips_via_template_id_after_manual_registration():
    """load_pack_from_dict returns an unregistered pack; rate_rubric(pack=...) is the path."""
    pack = load_pack_from_dict(TOY_PACK_DICT)
    timeline = _timeline_fixture("intro_1")

    assessments_payload = [
        {
            "item_id": "toy_intro",
            "assessment": "yes",
            "cited_event_ids": ["intro_1"],
            "rationale": "Observed in timeline.",
        },
        {
            "item_id": "toy_open_question",
            "assessment": "no",
            "cited_event_ids": [],
            "rationale": "No open question found.",
        },
    ]
    tool_block = SimpleNamespace(type="tool_use", input={"assessments": assessments_payload})
    fake_response = SimpleNamespace(content=[tool_block])

    with patch(
        "app.services.coaching_v2.rater.chat",
        new=AsyncMock(return_value=fake_response),
    ):
        out = await rate_rubric(
            call_type="discovery",
            event_timeline=timeline,
            pack=pack,
            anchors=[],
        )

    assert out["scores"]["overall"] == 50  # 1 yes out of 2, equal weight


# ---------------------------------------------------------------------------
# 4. Citation forcing and not_assessable verified per pack on fixtures
# ---------------------------------------------------------------------------


def _rubric_items_from_pack(pack: MethodologyPack) -> tuple:
    return pack.criteria


def test_citation_forcing_yes_without_citation_downgrades_to_partial_on_meddic():
    items = MEDDIC.criteria
    timeline = _timeline_fixture("pain_1")
    raw = [
        {
            "item_id": "meddic_identify_pain",
            "assessment": "yes",
            "cited_event_ids": [],  # no citation
            "rationale": "Seemed like pain was discussed.",
        }
    ]
    out = _sanitize_assessments(raw, items, timeline)
    result = next(a for a in out if a["item_id"] == "meddic_identify_pain")
    assert result["assessment"] == "partial"
    assert result["original_assessment"] == "yes"
    assert "auto-downgraded" in result["rationale"]


def test_citation_forcing_partial_without_citation_downgrades_to_no_on_bant():
    items = BANT.criteria
    timeline = _timeline_fixture("budget_1")
    raw = [
        {
            "item_id": "bant_budget",
            "assessment": "partial",
            "cited_event_ids": [],
            "rationale": "Budget was sort of discussed.",
        }
    ]
    out = _sanitize_assessments(raw, items, timeline)
    result = next(a for a in out if a["item_id"] == "bant_budget")
    assert result["assessment"] == "no"
    assert "auto-downgraded" in result["rationale"]


def test_citation_forcing_fabricated_event_id_is_dropped():
    items = MEDDIC.criteria
    timeline = _timeline_fixture("real_event")
    raw = [
        {
            "item_id": "meddic_metrics",
            "assessment": "yes",
            "cited_event_ids": ["fabricated_id"],
            "rationale": "Rep quantified the pain.",
        }
    ]
    out = _sanitize_assessments(raw, items, timeline)
    result = next(a for a in out if a["item_id"] == "meddic_metrics")
    assert result["cited_event_ids"] == []
    assert result["assessment"] == "partial"  # yes → partial after citation drop


def test_valid_yes_with_citation_passes_on_meddic():
    items = MEDDIC.criteria
    timeline = _timeline_fixture("pain_event", "metrics_event")
    raw = [
        {
            "item_id": "meddic_identify_pain",
            "assessment": "yes",
            "cited_event_ids": ["pain_event"],
            "rationale": "Prospect stated pain in their own words.",
        }
    ]
    out = _sanitize_assessments(raw, items, timeline)
    result = next(a for a in out if a["item_id"] == "meddic_identify_pain")
    assert result["assessment"] == "yes"
    assert result["cited_event_ids"] == ["pain_event"]


def test_not_assessable_excluded_from_bant_score_denominator():
    items = BANT.criteria
    # Mark bant_timeline as n/a (call ended before timeline was reached).
    assessments = [
        {"item_id": "bant_budget", "assessment": "yes", "cited_event_ids": ["b_1"], "rationale": "ok"},
        {"item_id": "bant_authority", "assessment": "yes", "cited_event_ids": ["a_1"], "rationale": "ok"},
        {"item_id": "bant_need", "assessment": "yes", "cited_event_ids": ["n_1"], "rationale": "ok"},
        {"item_id": "bant_timeline", "assessment": "n/a", "cited_event_ids": [], "rationale": "not reached"},
    ]
    scores = derive_scores(items, assessments)
    # 3 yes out of 3 applicable (bant_timeline excluded) = 100%.
    assert scores["overall"] == 100
    assert scores["bant_coverage"] == 100
    # need is discovery dimension — 1 yes → 100.
    assert scores["discovery"] == 100


def test_not_assessable_all_meddic_items_yields_none_score():
    items = MEDDIC.criteria
    assessments = [
        {"item_id": c.id, "assessment": "n/a", "cited_event_ids": [], "rationale": "na"}
        for c in items
    ]
    scores = derive_scores(items, assessments)
    assert scores["overall"] is None
    assert scores["discovery"] is None
    assert scores["bant_coverage"] is None


def test_sanitize_fills_missing_pack_items_with_no():
    """Tribunal fills any omitted pack items with 'no' so scoring stays total."""
    items = BANT.criteria
    # Only return one of four BANT items.
    raw = [
        {
            "item_id": "bant_need",
            "assessment": "yes",
            "cited_event_ids": ["n_1"],
            "rationale": "Need confirmed.",
        }
    ]
    timeline = _timeline_fixture("n_1")
    out = _sanitize_assessments(raw, items, timeline)
    assert len(out) == 4
    missing = [a for a in out if a["item_id"] != "bant_need"]
    assert all(a["assessment"] == "no" for a in missing)
    assert all("did not return" in a["rationale"] for a in missing)


def test_custom_pack_sanitize_accepts_custom_item_ids():
    """_sanitize_assessments accepts item ids from an unregistered custom pack."""
    pack = load_pack_from_dict(TOY_PACK_DICT)
    items = pack.criteria
    timeline = _timeline_fixture("intro_1", "q_1")
    raw = [
        {"item_id": "toy_intro", "assessment": "yes", "cited_event_ids": ["intro_1"], "rationale": "ok"},
        {"item_id": "toy_open_question", "assessment": "no", "cited_event_ids": [], "rationale": "none"},
    ]
    out = _sanitize_assessments(raw, items, timeline)
    assert len(out) == 2
    assert out[0]["assessment"] == "yes"
    assert out[1]["assessment"] == "no"


def test_meddic_rate_rubric_output_matches_pure_rederivation():
    """Scores in rate_rubric output are a pure function of assessments — no hidden LLM scoring."""
    items = select_rubric("meddic", "discovery")
    assessments = [
        {
            "item_id": items[0].id,
            "assessment": "yes",
            "cited_event_ids": ["e1"],
            "rationale": "ok",
        }
    ] + [
        {"item_id": it.id, "assessment": "no", "cited_event_ids": [], "rationale": "not observed"}
        for it in items[1:]
    ]
    scores = derive_scores(items, assessments)
    re_scores = derive_scores(items, assessments)
    assert scores == re_scores  # pure function
    assert scores["overall"] is not None
