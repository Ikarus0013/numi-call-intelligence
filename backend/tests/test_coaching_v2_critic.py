"""Unit tests for the v2 adversarial critic (NUM-340, Phase 3).

The critic has two load-bearing invariants we must pin in tests:

1. **Asymmetric: never upgrades.** The tool schema's `disagreement` enum
   has no upgrade token; the synthesizer additionally demotes any
   accidental upgrade back to confirm. Both layers are exercised here.

2. **Downgrades require event citations.** A downgrade without a cited
   event id is auto-reverted to confirm — this is the noise filter that
   prevents the critic from inventing downgrades.

Score re-derivation is also exercised: after critic synthesis, the
overall score must drop (or stay equal) — never rise.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.services.coaching_v2.critic import (
    _DISAGREEMENT_VALUES,
    _build_critic_tool,
    _is_downgrade,
    _sanitize_verdicts,
    apply_critic,
    critique_rubric,
)
from app.services.coaching_v2.rater import derive_scores
from app.services.coaching_v2.rubrics import select_rubric


def _timeline_with_ids(*ids: str) -> dict:
    return {
        "version": 1,
        "events_by_type": {},
        "flat": [
            {
                "event_id": eid,
                "type": "question",
                "timestamp_seconds": 0.0,
                "verbatim_quote": "q",
            }
            for eid in ids
        ],
    }


def _rubric_output_all_yes(call_type: str = "discovery") -> dict:
    """Build a Phase 2 rubric output where every item is `yes`."""
    items = select_rubric(None, call_type)
    return {
        "version": 1,
        "call_type": call_type,
        "items": [
            {
                "id": it.id,
                "description": it.description,
                "dimension": it.dimension,
                "weight": it.weight,
            }
            for it in items
        ],
        "assessments": [
            {
                "item_id": it.id,
                "assessment": "yes",
                "original_assessment": "yes",
                "cited_event_ids": ["q_1"],
                "rationale": "observed",
            }
            for it in items
        ],
        "scores": derive_scores(
            items,
            [
                {"item_id": it.id, "assessment": "yes", "cited_event_ids": ["q_1"]}
                for it in items
            ],
        ),
    }


# ---- structural invariants -------------------------------------------


def test_disagreement_enum_has_no_upgrade_token():
    # Anchor the schema-level "cannot upgrade" guarantee: there must be
    # no token that would let the model move no→partial→yes in reverse.
    # NUM-850 adds void_not_assessable (remove from score) — still not an
    # upgrade path; the clamp in apply_critic guarantees the numbers.
    assert _DISAGREEMENT_VALUES == (
        "confirm",
        "downgrade_to_partial",
        "downgrade_to_no",
        "void_not_assessable",
    )
    for token in _DISAGREEMENT_VALUES:
        assert "upgrade" not in token


def test_build_critic_tool_enumerates_only_reviewable_ids():
    tool = _build_critic_tool(["item_a", "item_b"])
    item_id_enum = (
        tool["input_schema"]["properties"]["verdicts"]["items"]["properties"]["item_id"][
            "enum"
        ]
    )
    assert item_id_enum == ["item_a", "item_b"]
    disagreement_enum = (
        tool["input_schema"]["properties"]["verdicts"]["items"]["properties"][
            "disagreement"
        ]["enum"]
    )
    assert "upgrade" not in " ".join(disagreement_enum)


def test_is_downgrade_ordering():
    assert _is_downgrade("yes", "partial")
    assert _is_downgrade("yes", "no")
    assert _is_downgrade("partial", "no")
    assert not _is_downgrade("partial", "yes")
    assert not _is_downgrade("no", "partial")
    assert not _is_downgrade("yes", "yes")
    assert not _is_downgrade("partial", "partial")
    # n/a is excluded from the ordering — never a valid downgrade target.
    assert not _is_downgrade("yes", "n/a")
    assert not _is_downgrade("n/a", "no")


# ---- sanitization ----------------------------------------------------


def test_sanitize_demotes_partial_to_partial_to_confirm():
    # A "downgrade" that is not strictly lower must collapse to confirm.
    raw = [
        {
            "item_id": "x",
            "disagreement": "downgrade_to_partial",
            "counter_evidence": "weak",
            "cited_event_ids": ["q_1"],
        }
    ]
    out = _sanitize_verdicts(raw, {"x"}, {"x": "partial"}, {"q_1"})
    assert out[0]["disagreement"] == "confirm"
    assert out[0]["from_assessment"] == "partial"
    assert out[0]["to_assessment"] == "partial"


def test_sanitize_reverts_downgrade_without_citation():
    raw = [
        {
            "item_id": "x",
            "disagreement": "downgrade_to_no",
            "counter_evidence": "no evidence",
            "cited_event_ids": [],
        }
    ]
    out = _sanitize_verdicts(raw, {"x"}, {"x": "yes"}, {"q_1"})
    assert out[0]["disagreement"] == "confirm"
    assert out[0]["to_assessment"] == "yes"
    assert "auto-reverted" in out[0]["counter_evidence"]


def test_sanitize_drops_unknown_event_ids_and_reverts():
    raw = [
        {
            "item_id": "x",
            "disagreement": "downgrade_to_partial",
            "counter_evidence": "rep was vague",
            "cited_event_ids": ["fabricated"],  # not in timeline
        }
    ]
    out = _sanitize_verdicts(raw, {"x"}, {"x": "yes"}, {"q_1"})
    # All citations dropped → reverted to confirm.
    assert out[0]["cited_event_ids"] == []
    assert out[0]["disagreement"] == "confirm"


def test_sanitize_keeps_real_downgrade_with_citation():
    raw = [
        {
            "item_id": "x",
            "disagreement": "downgrade_to_partial",
            "counter_evidence": "rep cited q_1 but it was leading",
            "cited_event_ids": ["q_1", "fabricated"],
        }
    ]
    out = _sanitize_verdicts(raw, {"x"}, {"x": "yes"}, {"q_1"})
    assert out[0]["disagreement"] == "downgrade_to_partial"
    assert out[0]["from_assessment"] == "yes"
    assert out[0]["to_assessment"] == "partial"
    # Fabricated event id stripped; real one kept.
    assert out[0]["cited_event_ids"] == ["q_1"]


def test_sanitize_drops_items_not_in_reviewable_set():
    # The model tried to "downgrade" an item the rater marked `no`.
    # That item is not in reviewable_ids and must be silently dropped.
    raw = [
        {
            "item_id": "x",
            "disagreement": "downgrade_to_no",
            "counter_evidence": "",
            "cited_event_ids": ["q_1"],
        }
    ]
    out = _sanitize_verdicts(raw, set(), {"x": "no"}, {"q_1"})
    assert out == []


def test_sanitize_dedupes_duplicate_item_ids():
    raw = [
        {
            "item_id": "x",
            "disagreement": "downgrade_to_partial",
            "counter_evidence": "first",
            "cited_event_ids": ["q_1"],
        },
        {
            "item_id": "x",
            "disagreement": "confirm",
            "counter_evidence": "second",
            "cited_event_ids": [],
        },
    ]
    out = _sanitize_verdicts(raw, {"x"}, {"x": "yes"}, {"q_1"})
    assert len(out) == 1
    assert out[0]["counter_evidence"].startswith("first")


# ---- apply_critic ----------------------------------------------------


def test_apply_critic_downgrades_and_rederives_scores():
    rubric = _rubric_output_all_yes("discovery")
    score_before = rubric["scores"]["overall"]
    assert score_before == 100

    # Downgrade the first item from yes → no.
    first_id = rubric["assessments"][0]["item_id"]
    deltas = {
        "verdicts": [
            {
                "item_id": first_id,
                "disagreement": "downgrade_to_no",
                "from_assessment": "yes",
                "to_assessment": "no",
                "counter_evidence": "no real evidence",
                "cited_event_ids": ["q_1"],
            }
        ]
    }
    out = apply_critic(rubric, deltas)
    downgraded = next(a for a in out["assessments"] if a["item_id"] == first_id)
    assert downgraded["assessment"] == "no"
    assert downgraded["pre_critic_assessment"] == "yes"
    # Scores must move down — never up.
    assert out["scores"]["overall"] < score_before


def test_apply_critic_ignores_attempted_upgrade():
    # Defence in depth: even if a verdict somehow claims a downgrade with
    # to_assessment > from_assessment, apply_critic must NOT mutate the
    # assessment.
    rubric = _rubric_output_all_yes("discovery")
    first_id = rubric["assessments"][0]["item_id"]
    rubric["assessments"][0]["assessment"] = "no"
    deltas = {
        "verdicts": [
            {
                "item_id": first_id,
                "disagreement": "downgrade_to_partial",  # would be an upgrade
                "from_assessment": "no",
                "to_assessment": "partial",
                "counter_evidence": "x",
                "cited_event_ids": ["q_1"],
            }
        ]
    }
    out = apply_critic(rubric, deltas)
    first = next(a for a in out["assessments"] if a["item_id"] == first_id)
    assert first["assessment"] == "no"
    assert "pre_critic_assessment" not in first


def test_apply_critic_is_pure_does_not_mutate_input():
    rubric = _rubric_output_all_yes("discovery")
    first_id = rubric["assessments"][0]["item_id"]
    deltas = {
        "verdicts": [
            {
                "item_id": first_id,
                "disagreement": "downgrade_to_no",
                "from_assessment": "yes",
                "to_assessment": "no",
                "counter_evidence": "x",
                "cited_event_ids": ["q_1"],
            }
        ]
    }
    apply_critic(rubric, deltas)
    # Original assessment untouched.
    assert rubric["assessments"][0]["assessment"] == "yes"


# ---- critique_rubric end-to-end with mocked anthropic ----------------


@pytest.mark.asyncio
async def test_critique_rubric_skips_llm_when_no_yes_or_partial():
    # All items are `no` — critic has nothing to challenge.
    items = select_rubric(None, "discovery")
    rubric = {
        "version": 1,
        "call_type": "discovery",
        "items": [
            {
                "id": it.id,
                "description": it.description,
                "dimension": it.dimension,
                "weight": it.weight,
            }
            for it in items
        ],
        "assessments": [
            {"item_id": it.id, "assessment": "no", "cited_event_ids": [], "rationale": "x"}
            for it in items
        ],
        "scores": derive_scores(
            items, [{"item_id": it.id, "assessment": "no", "cited_event_ids": []} for it in items]
        ),
    }

    with patch(
        "app.services.coaching_v2.critic.chat",
        new=AsyncMock(),
    ) as mock_create:
        deltas = await critique_rubric(
            rubric_output=rubric, event_timeline=_timeline_with_ids("q_1")
        )

    mock_create.assert_not_called()
    assert deltas["verdicts"] == []
    assert deltas["stats"]["downgrade_count"] == 0


@pytest.mark.asyncio
async def test_critique_rubric_applies_downgrades_and_lowers_score():
    rubric = _rubric_output_all_yes("discovery")
    timeline = _timeline_with_ids("q_1", "q_2", "q_3")

    # Mock the model to downgrade the first two yes items.
    first_two = [a["item_id"] for a in rubric["assessments"][:2]]
    verdicts_payload = [
        {
            "item_id": first_two[0],
            "disagreement": "downgrade_to_no",
            "counter_evidence": "no event clearly demonstrates this",
            "cited_event_ids": ["q_1"],
        },
        {
            "item_id": first_two[1],
            "disagreement": "downgrade_to_partial",
            "counter_evidence": "evidence is ambiguous",
            "cited_event_ids": ["q_2"],
        },
    ]
    tool_block = SimpleNamespace(type="tool_use", input={"verdicts": verdicts_payload})
    fake_response = SimpleNamespace(content=[tool_block])

    with patch(
        "app.services.coaching_v2.critic.chat",
        new=AsyncMock(return_value=fake_response),
    ):
        deltas = await critique_rubric(
            rubric_output=rubric, event_timeline=timeline
        )

    assert deltas["stats"]["downgrade_count"] == 2
    assert deltas["stats"]["downgrade_rate"] > 0
    # score_after must be strictly less than score_before (anti-inflation).
    before = deltas["stats"]["score_before"]["overall"]
    after = deltas["stats"]["score_after"]["overall"]
    assert after < before
    assert deltas["stats"]["overall_delta"] == after - before


@pytest.mark.asyncio
async def test_critique_rubric_raises_when_no_tool_block():
    rubric = _rubric_output_all_yes("discovery")
    fake_response = SimpleNamespace(content=[])
    with patch(
        "app.services.coaching_v2.critic.chat",
        new=AsyncMock(return_value=fake_response),
    ):
        with pytest.raises(ValueError, match="no tool_use block"):
            await critique_rubric(
                rubric_output=rubric, event_timeline=_timeline_with_ids("q_1")
            )


@pytest.mark.asyncio
async def test_critique_rubric_blocks_attempted_upgrade_from_model():
    # The model is structurally prevented from emitting an upgrade — but
    # if it tries (e.g. a malformed value bypassing the enum), the
    # sanitizer must absorb it and the synthesis must not mutate anything.
    rubric = _rubric_output_all_yes("discovery")
    first_id = rubric["assessments"][0]["item_id"]
    # Manually set this assessment to `no` so a "downgrade_to_partial" would
    # be an upgrade.
    rubric["assessments"][0]["assessment"] = "no"

    verdicts_payload = [
        {
            "item_id": first_id,
            "disagreement": "downgrade_to_partial",
            "counter_evidence": "trying to upgrade",
            "cited_event_ids": ["q_1"],
        }
    ]
    tool_block = SimpleNamespace(type="tool_use", input={"verdicts": verdicts_payload})
    fake_response = SimpleNamespace(content=[tool_block])

    # Item is now `no` (not reviewable) so the sanitizer drops the verdict
    # entirely. The first assessment must stay at `no` — no upgrade slipped
    # through. (score_before reflects the input rubric's pre-mutation
    # `scores` field while score_after re-derives from the mutated
    # assessments, so they are NOT required to be equal here.)
    with patch(
        "app.services.coaching_v2.critic.chat",
        new=AsyncMock(return_value=fake_response),
    ):
        deltas = await critique_rubric(
            rubric_output=rubric, event_timeline=_timeline_with_ids("q_1")
        )

    assert deltas["verdicts"] == []
    # The first assessment must remain `no` — the would-be upgrade was
    # absorbed. Synthesize the rubric ourselves to confirm.
    synthesized = apply_critic(rubric, deltas)
    first_assessment = next(
        a for a in synthesized["assessments"] if a["item_id"] == first_id
    )
    assert first_assessment["assessment"] == "no"
    assert "pre_critic_assessment" not in first_assessment


# ---- void_not_assessable + never-raise clamp (NUM-850) -----------------


def _two_item_rubric_output() -> dict:
    """yes + partial on two real items, equal context for void tests."""
    items = select_rubric(None, "discovery")[:2]
    assessments = [
        {
            "item_id": items[0].id,
            "assessment": "yes",
            "original_assessment": "yes",
            "cited_event_ids": ["q_1"],
            "rationale": "observed",
        },
        {
            "item_id": items[1].id,
            "assessment": "partial",
            "original_assessment": "partial",
            "cited_event_ids": ["q_1"],
            "rationale": "weakly observed",
        },
    ]
    return {
        "version": 3,
        "call_type": "discovery",
        "items": [
            {
                "id": it.id,
                "description": it.description,
                "dimension": it.dimension,
                "weight": it.weight,
            }
            for it in items
        ],
        "assessments": assessments,
        "scores": derive_scores(items, assessments),
    }


def test_sanitize_keeps_void_without_citation_but_demotes_void_without_reason():
    timeline = _timeline_with_ids("q_1")
    from app.services.coaching_v2.critic import _valid_event_ids

    rubric_output = _two_item_rubric_output()
    item_id = rubric_output["assessments"][1]["item_id"]
    current = {a["item_id"]: a["assessment"] for a in rubric_output["assessments"]}

    # Void with a reason but no citation survives — it asserts an absence.
    verdicts = _sanitize_verdicts(
        [
            {
                "item_id": item_id,
                "disagreement": "void_not_assessable",
                "counter_evidence": "no event bears on this item",
                "cited_event_ids": [],
            }
        ],
        set(current),
        current,
        _valid_event_ids(timeline),
    )
    assert verdicts[0]["disagreement"] == "void_not_assessable"
    assert verdicts[0]["to_assessment"] == "not_assessable"

    # Void with NO reason is noise → demoted to confirm.
    verdicts = _sanitize_verdicts(
        [
            {
                "item_id": item_id,
                "disagreement": "void_not_assessable",
                "counter_evidence": "",
                "cited_event_ids": [],
            }
        ],
        set(current),
        current,
        _valid_event_ids(timeline),
    )
    assert verdicts[0]["disagreement"] == "confirm"
    assert verdicts[0]["to_assessment"] == "partial"


def test_apply_critic_void_clamps_score_that_would_rise():
    # Voiding a `partial` on a call scoring above 50% shrinks the
    # denominator and would RAISE the weighted mean (yes=1.0 alone scores
    # 100 vs 75 before). The clamp must hold the final number at the
    # pre-critic value and record the clamped dimension.
    rubric_output = _two_item_rubric_output()
    before_overall = rubric_output["scores"]["overall"]
    partial_id = rubric_output["assessments"][1]["item_id"]

    out = apply_critic(
        rubric_output,
        {
            "verdicts": [
                {
                    "item_id": partial_id,
                    "disagreement": "void_not_assessable",
                    "from_assessment": "partial",
                    "to_assessment": "not_assessable",
                    "counter_evidence": "no event bears on this item",
                    "cited_event_ids": [],
                }
            ]
        },
    )

    voided = next(a for a in out["assessments"] if a["item_id"] == partial_id)
    assert voided["assessment"] == "not_assessable"
    assert voided["pre_critic_assessment"] == "partial"
    # Raw re-derivation would be 100 (the lone yes); the clamp holds the
    # final number at the pre-critic value.
    assert before_overall < 100
    assert out["scores"]["overall"] == before_overall
    assert "overall" in out["critic_clamped_dimensions"]
    # Input not mutated.
    assert rubric_output["assessments"][1]["assessment"] == "partial"


def test_apply_critic_void_that_lowers_score_is_not_clamped():
    # Voiding the only-scoring item leaves nothing earned — score drops
    # (or empties); the clamp must never push a score UP.
    rubric_output = _two_item_rubric_output()
    yes_id = rubric_output["assessments"][0]["item_id"]
    out = apply_critic(
        rubric_output,
        {
            "verdicts": [
                {
                    "item_id": yes_id,
                    "disagreement": "void_not_assessable",
                    "from_assessment": "yes",
                    "to_assessment": "not_assessable",
                    "counter_evidence": "cited events are irrelevant to the item",
                    "cited_event_ids": [],
                }
            ]
        },
    )
    # Only the partial remains: 0.5*w/w = 50, below the pre-critic mean.
    assert out["scores"]["overall"] == 50
    assert "overall" not in out["critic_clamped_dimensions"]


@pytest.mark.asyncio
async def test_critique_rubric_stats_include_downgrade_telemetry():
    rubric_output = _two_item_rubric_output()
    partial_id = rubric_output["assessments"][1]["item_id"]
    timeline = _timeline_with_ids("q_1")

    tool_block = SimpleNamespace(
        type="tool_use",
        input={
            "verdicts": [
                {
                    "item_id": rubric_output["assessments"][0]["item_id"],
                    "disagreement": "downgrade_to_partial",
                    "counter_evidence": "cited event is ambiguous",
                    "cited_event_ids": ["q_1"],
                },
                {
                    "item_id": partial_id,
                    "disagreement": "void_not_assessable",
                    "counter_evidence": "no event bears on this item",
                    "cited_event_ids": [],
                },
            ]
        },
    )
    fake_response = SimpleNamespace(content=[tool_block])

    with patch(
        "app.services.coaching_v2.critic.chat",
        new=AsyncMock(return_value=fake_response),
    ):
        deltas = await critique_rubric(
            rubric_output=rubric_output, event_timeline=timeline
        )

    assert deltas["version"] == 2
    stats = deltas["stats"]
    assert stats["downgrade_count"] == 2
    assert stats["downgrades_by_verdict"] == {
        "downgrade_to_partial": 1,
        "downgrade_to_no": 0,
        "void_not_assessable": 1,
    }
    assert "clamped_dimensions" in stats
    # yes→partial + void leaves a lone partial: 50 ≤ 75 before. Never above.
    assert stats["score_after"]["overall"] <= stats["score_before"]["overall"]
