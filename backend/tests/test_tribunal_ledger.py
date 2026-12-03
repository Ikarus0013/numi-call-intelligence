"""Unit tests for the score audit ledger (NUM-850).

The ledger is a pure function of the rater output, the critic deltas,
and the post-critic final output. Tests pin:

- one entry per rubric item, carrying the rubric anchor + evidence chain;
- mechanical sanitizer interventions surfaced explicitly;
- critic verdicts joined per item (None when not reviewed / critic failed);
- pre-critic vs final scores + clamp record;
- telemetry counts (not_assessable, n/a, interventions, critic stats).
"""

from __future__ import annotations

from app.services.coaching_v2.critic import apply_critic
from app.services.coaching_v2.ledger import LEDGER_VERSION, build_audit_ledger
from app.services.coaching_v2.rater import derive_scores
from app.services.coaching_v2.rubrics import select_rubric


def _rater_output() -> dict:
    items = select_rubric(None, "discovery")[:4]
    assessments = [
        {
            "item_id": items[0].id,
            "assessment": "yes",
            "original_assessment": "yes",
            "cited_event_ids": ["e_1"],
            "rationale": "observed",
            "rubric_anchor": items[0].description,
        },
        {
            # Sanitizer enforced the citation invariant: uncited yes → partial.
            "item_id": items[1].id,
            "assessment": "partial",
            "original_assessment": "yes",
            "cited_event_ids": [],
            "rationale": "claimed without citation [auto-downgraded: no event citation provided]",
            "rubric_anchor": items[1].description,
        },
        {
            "item_id": items[2].id,
            "assessment": "not_assessable",
            "original_assessment": "not_assessable",
            "cited_event_ids": [],
            "rationale": "phase never happened",
            "rubric_anchor": items[2].description,
        },
        {
            # Rater omitted this item; sanitizer filled it as no.
            "item_id": items[3].id,
            "assessment": "no",
            "original_assessment": None,
            "cited_event_ids": [],
            "rationale": "Rater did not return an assessment for this item.",
            "rubric_anchor": items[3].description,
        },
    ]
    return {
        "version": 3,
        "template_id": "generic_discovery",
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


def _critic_deltas(rater_output: dict) -> dict:
    yes_id = rater_output["assessments"][0]["item_id"]
    partial_id = rater_output["assessments"][1]["item_id"]
    return {
        "version": 2,
        "model": "claude-sonnet-4-6",
        "verdicts": [
            {
                "item_id": yes_id,
                "disagreement": "downgrade_to_partial",
                "from_assessment": "yes",
                "to_assessment": "partial",
                "counter_evidence": "cited event is ambiguous",
                "cited_event_ids": ["e_1"],
            },
            {
                "item_id": partial_id,
                "disagreement": "confirm",
                "from_assessment": "partial",
                "to_assessment": "partial",
                "counter_evidence": "defensible",
                "cited_event_ids": [],
            },
        ],
        "stats": {"downgrade_count": 1, "items_reviewed": 2},
    }


def test_ledger_has_one_entry_per_item_with_anchor_and_evidence():
    rater_output = _rater_output()
    deltas = _critic_deltas(rater_output)
    final = apply_critic(rater_output, deltas)

    ledger = build_audit_ledger(
        rater_output=rater_output, critic_deltas=deltas, final_output=final
    )

    assert ledger["version"] == LEDGER_VERSION
    assert ledger["template_id"] == "generic_discovery"
    assert len(ledger["entries"]) == len(rater_output["items"])

    by_id = {e["item_id"]: e for e in ledger["entries"]}
    anchors = {m["id"]: m["description"] for m in rater_output["items"]}
    for item_id, entry in by_id.items():
        assert entry["rubric_anchor"] == anchors[item_id]
        assert "cited_event_ids" in entry["rater"]

    # Downgraded item: rater said yes, critic lowered to partial.
    downgraded = by_id[rater_output["assessments"][0]["item_id"]]
    assert downgraded["rater"]["assessment"] == "yes"
    assert downgraded["critic"]["verdict"] == "downgrade_to_partial"
    assert downgraded["final_assessment"] == "partial"
    assert downgraded["points_earned"] == 0.5 * downgraded["weight"]


def test_ledger_surfaces_mechanical_interventions():
    rater_output = _rater_output()
    ledger = build_audit_ledger(rater_output=rater_output)
    by_id = {e["item_id"]: e for e in ledger["entries"]}

    uncited = by_id[rater_output["assessments"][1]["item_id"]]
    assert (
        uncited["rater"]["mechanical_intervention"]
        == "auto_downgraded_uncited_yes_to_partial"
    )
    filled = by_id[rater_output["assessments"][3]["item_id"]]
    assert filled["rater"]["mechanical_intervention"] == "filled_missing_as_no"
    assert ledger["telemetry"]["rater_mechanical_interventions"] == 2


def test_ledger_marks_not_assessable_unscored():
    rater_output = _rater_output()
    ledger = build_audit_ledger(rater_output=rater_output)
    by_id = {e["item_id"]: e for e in ledger["entries"]}

    refused = by_id[rater_output["assessments"][2]["item_id"]]
    assert refused["final_assessment"] == "not_assessable"
    assert refused["scored"] is False
    assert refused["points_earned"] is None
    assert refused["points_possible"] is None
    assert ledger["telemetry"]["not_assessable_count"] == 1
    assert ledger["telemetry"]["scored_items"] == 3


def test_ledger_without_critic_has_null_critic_blocks():
    # Critic failed or was skipped: the ledger still exists, every critic
    # block is None, and final == pre-critic scores.
    rater_output = _rater_output()
    ledger = build_audit_ledger(rater_output=rater_output)
    assert all(e["critic"] is None for e in ledger["entries"])
    assert ledger["scores"]["final"] == ledger["scores"]["pre_critic"]
    assert ledger["telemetry"]["critic"] is None


def test_ledger_is_deterministic():
    rater_output = _rater_output()
    deltas = _critic_deltas(rater_output)
    final = apply_critic(rater_output, deltas)
    a = build_audit_ledger(
        rater_output=rater_output, critic_deltas=deltas, final_output=final
    )
    b = build_audit_ledger(
        rater_output=rater_output, critic_deltas=deltas, final_output=final
    )
    assert a == b
