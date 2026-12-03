"""L5 synthesis layer tests (NUM-854).

Three blocks:

1. Unit tests over hand-built inputs — one priority point, ranking
   order, replay typing, praise budget, baseline deltas, determinism.
2. BetrVG schema invariant — no ranked-list surface anywhere in the
   baselines payload.
3. Planted-flaw register gate — replayed over the committed tribunal
   records (same key-free pattern as test_v3_tribunal_eval): on every
   scorable corpus fixture the planted flaw IS the priority coaching
   point, and on every strong contrast twin it is NOT.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.services.coaching_v2.calibration import MAX_PRAISE_ITEMS
from app.services.coaching_v2.derived_detections import run_derived_detections
from app.services.coaching_v2.synthesis import (
    build_baselines,
    build_synthesis,
)
from tests.fixtures.v3_planted_flaw_corpus import (
    CONTRAST_PAIRS,
    PLANTED_FLAW_CASES,
)

RUNS_DIR = Path(__file__).parent.parent / "evals" / "runs" / "tribunal"

_REFUSAL_CALL_TYPES = {"no_show", "internal"}


# ---------------------------------------------------------------------------
# Unit fixtures
# ---------------------------------------------------------------------------


def _timeline(events: list[dict]) -> dict:
    return {"version": 1, "events_by_type": {}, "flat": events}


def _objection_timeline() -> dict:
    return _timeline([
        {
            "type": "objection",
            "event_id": "ev_obj1",
            "timestamp_seconds": 120.0,
            "verbatim_quote": "Das Budget ist schon vergeben.",
            "acknowledged_by_rep": False,
            "resolved": False,
        },
        {
            "type": "commitment",
            "event_id": "ev_co1",
            "timestamp_seconds": 400.0,
            "verbatim_quote": "Ich sende Donnerstag 10 Uhr eine Einladung.",
            "speaker": "rep",
            "strength": 0.9,
            "has_date": True,
        },
    ])


def _missed_objection_finding() -> dict:
    return {
        "detection_type": "missed_objection",
        "severity": "critical",
        "summary": "Objection at 2:00 was not acknowledged by the rep.",
        "cited_event_ids": ["ev_obj1"],
        "metadata": {"timestamp_seconds": 120.0},
    }


def _rubric_output(assessments: list[dict], items: list[dict], **extra) -> dict:
    return {
        "template_id": "generic_discovery",
        "call_type": "discovery",
        "scores": {"overall": 40},
        "assessments": assessments,
        "items": items,
        **extra,
    }


# ---------------------------------------------------------------------------
# 1. Priority point
# ---------------------------------------------------------------------------


def test_exactly_one_priority_point_with_required_fields():
    synth = build_synthesis(
        event_timeline=_objection_timeline(),
        derived_findings=[_missed_objection_finding()],
        rubric_output=_rubric_output(
            assessments=[{
                "item_id": "paraphrased_or_summarised",
                "assessment": "no",
                "cited_event_ids": [],
                "rationale": "No paraphrase event in the timeline.",
                "rubric_anchor": "Did the rep paraphrase?",
            }],
            items=[{
                "id": "paraphrased_or_summarised",
                "description": "Did the rep paraphrase?",
                "dimension": "discovery",
                "weight": 1.0,
            }],
        ),
    )
    point = synth["priority_point"]
    assert point is not None
    assert point["key"] == "missed_objection"
    assert point["severity"] == "critical"
    assert point["rubric_anchor"]
    assert point["cited_event_ids"] == ["ev_obj1"]
    assert point["citation"]["event_id"] == "ev_obj1"
    assert point["citation"]["verbatim_quote"] == "Das Budget ist schon vergeben."
    # The lesser finding ranks below, never beside.
    assert [f["key"] for f in synth["ranked_findings"]] == [
        "paraphrased_or_summarised"
    ]
    assert "should_have_said" not in synth["ranked_findings"][0]


def test_severity_outranks_leverage():
    timeline = _timeline([
        {
            "type": "objection", "event_id": "ev1",
            "timestamp_seconds": 60.0, "verbatim_quote": "Zu teuer.",
            "acknowledged_by_rep": False, "resolved": False,
        },
        {
            "type": "commitment", "event_id": "ev2",
            "timestamp_seconds": 500.0,
            "verbatim_quote": "Ich melde mich irgendwann.",
            "speaker": "rep", "strength": 0.2, "has_date": False,
        },
    ])
    findings = [
        _missed_objection_finding() | {"cited_event_ids": ["ev1"],
                                       "metadata": {"timestamp_seconds": 60.0}},
    ]
    synth = build_synthesis(
        event_timeline=timeline, derived_findings=findings, rubric_output=None
    )
    # critical missed_objection beats the high vague_next_step signal
    # despite both being detection-layer.
    assert synth["priority_point"]["key"] == "missed_objection"
    assert synth["ranked_findings"][0]["key"] == "vague_next_step"


def test_detection_layer_outranks_failed_rubric_items_at_same_severity():
    synth = build_synthesis(
        event_timeline=_timeline([]),
        derived_findings=[{
            "detection_type": "no_number_named",
            "severity": "high",
            "summary": "No quantified claim was made anywhere in the call.",
            "cited_event_ids": [],
            "metadata": {},
        }],
        rubric_output=_rubric_output(
            assessments=[{
                "item_id": "asked_2_plus_open_questions",
                "assessment": "no",
                "cited_event_ids": ["evq"],
                "rationale": "Both questions were closed.",
                "rubric_anchor": "Did the rep ask 2+ open questions?",
            }],
            items=[{
                "id": "asked_2_plus_open_questions",
                "description": "Did the rep ask 2+ open questions?",
                "dimension": "discovery",
                "weight": 2.0,
            }],
        ),
    )
    # no_next_step also fires (no commitments) — the point is that the
    # weight-2.0 rubric miss never beats detection-layer findings.
    assert synth["priority_point"]["source"] == "timeline_signal"
    keys = [synth["priority_point"]["key"]] + [
        f["key"] for f in synth["ranked_findings"]
    ]
    assert keys.index("no_number_named") < keys.index(
        "asked_2_plus_open_questions"
    )


def test_deterministic_output():
    kwargs = dict(
        event_timeline=_objection_timeline(),
        derived_findings=[_missed_objection_finding()],
        rubric_output=_rubric_output(assessments=[], items=[]),
        baselines=build_baselines(40, [55], [30, 40, 50]),
    )
    assert json.dumps(build_synthesis(**kwargs), sort_keys=True) == json.dumps(
        build_synthesis(**kwargs), sort_keys=True
    )


# ---------------------------------------------------------------------------
# 2. Should-have-said replay
# ---------------------------------------------------------------------------


def test_replay_is_typed_as_model_suggestion_with_quoted_moment():
    synth = build_synthesis(
        event_timeline=_objection_timeline(),
        derived_findings=[_missed_objection_finding()],
        rubric_output=None,
    )
    replay = synth["priority_point"]["should_have_said"]
    assert replay["type"] == "model_suggestion"
    assert replay["is_evidence"] is False
    assert replay["note"]
    assert replay["suggested_line"]
    # The actual moment is quoted from the timeline — that part IS evidence.
    assert replay["moment"]["event_id"] == "ev_obj1"
    assert replay["moment"]["verbatim_quote"] == "Das Budget ist schon vergeben."
    # The suggestion is never the transcript quote.
    assert replay["suggested_line"] != replay["moment"]["verbatim_quote"]


def test_replay_for_whole_call_finding_has_null_moment():
    synth = build_synthesis(
        event_timeline=_timeline([
            {
                "type": "commitment", "event_id": "c1",
                "timestamp_seconds": 300.0,
                "verbatim_quote": "Donnerstag 10 Uhr.",
                "speaker": "rep", "strength": 0.9,
            },
        ]),
        derived_findings=[{
            "detection_type": "no_number_named",
            "severity": "high",
            "summary": "No quantified claim was made anywhere in the call.",
            "cited_event_ids": [],
            "metadata": {},
        }],
        rubric_output=None,
    )
    replay = synth["priority_point"]["should_have_said"]
    assert replay["moment"] is None
    assert replay["type"] == "model_suggestion"


# ---------------------------------------------------------------------------
# 3. Praise budget
# ---------------------------------------------------------------------------


def test_praise_budget_enforced_from_calibration():
    strengths = [
        {"item_id": f"item_{i}", "description": "d", "weight": 2.0,
         "cited_event_ids": ["e"], "rationale": "r"}
        for i in range(5)
    ]
    synth = build_synthesis(
        event_timeline=None,
        derived_findings=None,
        rubric_output=_rubric_output(
            assessments=[], items=[],
            calibration={
                "praise_budget_cap": MAX_PRAISE_ITEMS,
                "praise_items_total": 5,
                # Defence in depth: even an over-budget upstream list is
                # clamped here.
                "top_strengths": strengths,
            },
        ),
    )
    praise = synth["praise"]
    assert praise["budget_cap"] == MAX_PRAISE_ITEMS
    assert len(praise["surfaced"]) == MAX_PRAISE_ITEMS
    assert praise["total_justified"] == 5


def test_praise_defaults_without_calibration():
    synth = build_synthesis(
        event_timeline=None, derived_findings=None, rubric_output=None
    )
    assert synth["praise"] == {
        "budget_cap": MAX_PRAISE_ITEMS,
        "total_justified": 0,
        "surfaced": [],
    }


# ---------------------------------------------------------------------------
# 4. Baselines (BetrVG-aware)
# ---------------------------------------------------------------------------


def test_baselines_own_best_and_team_median_deltas():
    baselines = build_baselines(62, [40, 71, 55], [30, 40, 50, 60, 90])
    assert baselines["own_best"] == {"score": 71, "delta": -9, "n_own": 3}
    assert baselines["team_median"] == {"score": 50.0, "delta": 12.0, "n_team": 5}
    assert baselines["aggregates_only"] is True


def test_baselines_handle_empty_history():
    baselines = build_baselines(62, [], [])
    assert baselines["own_best"] == {"score": None, "delta": None, "n_own": 0}
    assert baselines["team_median"] == {"score": None, "delta": None, "n_team": 0}


def test_baselines_have_no_ranked_list_surface():
    """BetrVG §87: aggregates only — no list of reps, calls, or scores
    anywhere in the baselines payload."""
    baselines = build_baselines(62, [40, 71, 55], [30, 40, 50, 60, 90])

    def assert_no_lists(node, path="baselines"):
        assert not isinstance(node, list), f"ranked-list surface at {path}"
        if isinstance(node, dict):
            for k, v in node.items():
                assert_no_lists(v, f"{path}.{k}")

    assert_no_lists(baselines)


# ---------------------------------------------------------------------------
# 5. Planted-flaw register gate (committed tribunal records, key-free)
# ---------------------------------------------------------------------------

# Per flaw type: the (source, key) pairs that count as "the flaw IS the
# coaching point". no_number_named accepts pain_not_quantified because
# both state the same whole-call absence (no quantified value) — the
# pain variant subsumes the generic one when pain points exist.
_FLAW_ACCEPT = {
    "missed_objection": {("derived_detection", "missed_objection")},
    "no_number_named": {
        ("derived_detection", "no_number_named"),
        ("derived_detection", "pain_not_quantified"),
    },
    "discount_cave": {("timeline_signal", "unconditioned_discount")},
    "unresolved_end": {
        ("timeline_signal", "no_next_step"),
        ("timeline_signal", "vague_next_step"),
    },
    "fake_next_step": {("timeline_signal", "vague_next_step")},
    "unresolved_objection_at_end": {
        ("derived_detection", "unresolved_objection_at_end")
    },
    "pain_not_quantified": {("derived_detection", "pain_not_quantified")},
    "price_before_value": {("derived_detection", "price_before_value")},
}


def _load_record(name: str) -> dict:
    return json.loads((RUNS_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _synthesize(timeline: dict, record: dict) -> dict:
    return build_synthesis(
        event_timeline=timeline,
        derived_findings=run_derived_detections(timeline),
        rubric_output=record["final_output"],
    )


def test_planted_flaw_is_the_priority_point_on_every_fixture():
    failures = []
    for case_id, case in sorted(PLANTED_FLAW_CASES.items()):
        if case.call_type in _REFUSAL_CALL_TYPES:
            continue
        synth = _synthesize(case.timeline, _load_record(case_id))
        point = synth["priority_point"]
        flaw = case.flaw_manifest[0]
        got = (point["source"], point["key"]) if point else None
        if got not in _FLAW_ACCEPT[flaw.flaw_type]:
            failures.append(f"{case_id}: flaw={flaw.flaw_type} got={got}")
    assert not failures, "planted flaw is not the coaching point on: " + (
        "; ".join(failures)
    )


def test_priority_point_carries_replay_and_citations_on_corpus():
    for case_id, case in sorted(PLANTED_FLAW_CASES.items()):
        if case.call_type in _REFUSAL_CALL_TYPES:
            continue
        point = _synthesize(case.timeline, _load_record(case_id))[
            "priority_point"
        ]
        assert point["severity"] in ("critical", "high", "medium"), case_id
        assert point["rubric_anchor"], case_id
        assert point["coaching_text"], case_id
        replay = point["should_have_said"]
        assert replay["type"] == "model_suggestion", case_id
        assert replay["is_evidence"] is False, case_id
        assert replay["suggested_line"], case_id


def test_strong_contrast_twin_priority_is_never_the_planted_flaw():
    failures = []
    for pair in CONTRAST_PAIRS:
        record = _load_record(f"{pair.pair_id}_strong")
        synth = _synthesize(pair.strong_timeline, record)
        point = synth["priority_point"]
        got = (point["source"], point["key"]) if point else None
        if got in _FLAW_ACCEPT[pair.flaw_type]:
            failures.append(f"{pair.pair_id}: flaw={pair.flaw_type} got={got}")
    assert not failures, "flaw survived on strong twin: " + "; ".join(failures)
