"""Unit tests for the calibration v0 module (NUM-852).

Tests are offline: no LLM calls, no network, no database.
Covers: percentile mapping, praise budget enforcement, uncertainty labeling,
and build_calibration top-level integration.
"""

from __future__ import annotations

import pytest

from app.services.coaching_v2.calibration import (
    CALIBRATING_THRESHOLD,
    EVAL_CORPUS_SCORES,
    MAX_PRAISE_ITEMS,
    MIN_CONFIDENT_SCORABLE_ITEMS,
    SCORECARD_DIMENSIONS,
    TEAM_CORPUS_THRESHOLD,
    build_calibration,
    score_to_percentile,
    _percentile_label,
    _select_top_strengths,
    _uncertainty_labels,
)


# ---------------------------------------------------------------------------
# Percentile mapping
# ---------------------------------------------------------------------------


def test_score_to_percentile_below_all_reference():
    """Score below all reference values → percentile 0.0."""
    assert score_to_percentile(0, [10, 20, 30]) == 0.0


def test_score_to_percentile_above_all_reference():
    """Score above all reference values → percentile 1.0 (n-1/n upper bound)."""
    # bisect_left(sorted([10,20,30]), 100) = 3; 3/3 = 1.0
    assert score_to_percentile(100, [10, 20, 30]) == 1.0


def test_score_to_percentile_exact_match():
    """Score equal to a reference value: counts as NOT below it."""
    # bisect_left([10,20,30], 20) = 1; 1/3 ≈ 0.333
    assert score_to_percentile(20, [10, 20, 30]) == pytest.approx(0.333, abs=0.001)


def test_score_to_percentile_empty_reference():
    assert score_to_percentile(50, []) == 0.0


def test_score_to_percentile_with_eval_corpus():
    """Sanity check using the hardcoded eval corpus prior."""
    # EVAL_CORPUS_SCORES = (4, 10, 22, 22, 28, 32, 38, 52, 88) n=9
    # score=28 → 4 values strictly below → 4/9 ≈ 0.444
    ref = list(EVAL_CORPUS_SCORES)
    assert score_to_percentile(28, ref) == pytest.approx(0.444, abs=0.001)


def test_score_to_percentile_mid_value():
    ref = list(EVAL_CORPUS_SCORES)
    # score=88 → 8 values below → 8/9 ≈ 0.889
    assert score_to_percentile(88, ref) == pytest.approx(0.889, abs=0.001)


def test_score_to_percentile_unsorted_reference_normalised():
    """Percentile is deterministic regardless of input list order."""
    assert score_to_percentile(30, [50, 10, 30, 20, 40]) == score_to_percentile(
        30, [10, 20, 30, 40, 50]
    )


# ---------------------------------------------------------------------------
# Percentile label
# ---------------------------------------------------------------------------


def test_percentile_label_top_10():
    assert _percentile_label(0.95) == "top 10%"


def test_percentile_label_top_25():
    assert _percentile_label(0.80) == "top 25%"


def test_percentile_label_above_average():
    assert _percentile_label(0.60) == "above average"


def test_percentile_label_below_average():
    assert _percentile_label(0.35) == "below average"


def test_percentile_label_bottom_25():
    assert _percentile_label(0.10) == "bottom 25%"


# ---------------------------------------------------------------------------
# Praise budget enforcement
# ---------------------------------------------------------------------------


def _make_items_meta(ids_weights: list[tuple[str, float]]) -> list[dict]:
    return [
        {"id": item_id, "weight": w, "description": f"Description of {item_id}"}
        for item_id, w in ids_weights
    ]


def _make_assessments(entries: list[tuple[str, str, list[str]]]) -> list[dict]:
    """entries: (item_id, assessment, cited_event_ids)"""
    return [
        {"item_id": iid, "assessment": asmt, "cited_event_ids": cids,
         "rationale": f"Rationale for {iid}"}
        for iid, asmt, cids in entries
    ]


def test_select_top_strengths_basic():
    items = _make_items_meta([("A", 2.0), ("B", 3.0), ("C", 1.0)])
    assessments = _make_assessments([
        ("A", "yes", ["ev1"]),
        ("B", "yes", ["ev2"]),
        ("C", "yes", ["ev3"]),
    ])
    result = _select_top_strengths(assessments, items, max_items=2)
    assert len(result) == 2
    # Highest weight first
    assert result[0]["item_id"] == "B"
    assert result[1]["item_id"] == "A"


def test_select_top_strengths_excludes_partial():
    items = _make_items_meta([("A", 2.0), ("B", 3.0)])
    assessments = _make_assessments([
        ("A", "partial", ["ev1"]),  # partial excluded
        ("B", "yes", ["ev2"]),
    ])
    result = _select_top_strengths(assessments, items, max_items=3)
    assert len(result) == 1
    assert result[0]["item_id"] == "B"


def test_select_top_strengths_excludes_uncited():
    items = _make_items_meta([("A", 2.0), ("B", 3.0)])
    assessments = _make_assessments([
        ("A", "yes", []),       # no citation → excluded
        ("B", "yes", ["ev2"]),
    ])
    result = _select_top_strengths(assessments, items, max_items=3)
    assert len(result) == 1
    assert result[0]["item_id"] == "B"


def test_select_top_strengths_respects_cap():
    items = _make_items_meta([(f"X{i}", float(i)) for i in range(10)])
    assessments = _make_assessments([
        (f"X{i}", "yes", [f"ev{i}"]) for i in range(10)
    ])
    result = _select_top_strengths(assessments, items, max_items=MAX_PRAISE_ITEMS)
    assert len(result) == MAX_PRAISE_ITEMS


def test_select_top_strengths_tie_breaking():
    """Equal-weight items are broken by item_id lexicographic order."""
    items = _make_items_meta([("Z", 1.0), ("A", 1.0), ("M", 1.0)])
    assessments = _make_assessments([
        ("Z", "yes", ["ev1"]),
        ("A", "yes", ["ev2"]),
        ("M", "yes", ["ev3"]),
    ])
    result = _select_top_strengths(assessments, items, max_items=2)
    ids = [r["item_id"] for r in result]
    # Lexicographically: A < M < Z → A and M should win
    assert ids == ["A", "M"]


def test_select_top_strengths_empty_assessments():
    items = _make_items_meta([("A", 1.0)])
    result = _select_top_strengths([], items, max_items=3)
    assert result == []


def test_select_top_strengths_result_has_citation_field():
    items = _make_items_meta([("A", 1.0)])
    assessments = _make_assessments([("A", "yes", ["ev1", "ev2"])])
    result = _select_top_strengths(assessments, items, max_items=1)
    assert result[0]["cited_event_ids"] == ["ev1", "ev2"]


# ---------------------------------------------------------------------------
# build_calibration — top-level integration
# ---------------------------------------------------------------------------


def _make_rubric_output(
    overall_score: int | None = 55,
    assessments: list[dict] | None = None,
    items_meta: list[dict] | None = None,
) -> dict:
    if items_meta is None:
        items_meta = [
            {"id": "disc_open", "weight": 2.0, "description": "Open question", "dimension": "discovery"},
            {"id": "obj_handle", "weight": 1.5, "description": "Handled objection", "dimension": "objection_handling"},
        ]
    if assessments is None:
        assessments = [
            {"item_id": "disc_open", "assessment": "yes", "cited_event_ids": ["ev1"], "rationale": "Good"},
            {"item_id": "obj_handle", "assessment": "no", "cited_event_ids": [], "rationale": "Missing"},
        ]
    return {
        "version": 2,
        "template_id": "generic_discovery",
        "call_type": "discovery",
        "items": items_meta,
        "assessments": assessments,
        "scores": {"overall": overall_score, "discovery": 60, "objection_handling": None},
    }


def test_build_calibration_returns_required_keys():
    cal = build_calibration(_make_rubric_output())
    required = {
        "version", "source", "n_reference", "calibrating", "calibrating_message",
        "overall_percentile", "percentile_label", "praise_budget_cap",
        "praise_items_total", "praise_items_surfaced", "top_strengths",
    }
    assert required.issubset(cal.keys()), f"Missing keys: {required - cal.keys()}"


def test_build_calibration_eval_corpus_source():
    cal = build_calibration(_make_rubric_output(), n_team_calls=0)
    assert cal["source"] == "eval_corpus"
    assert cal["n_reference"] == len(EVAL_CORPUS_SCORES)


def test_build_calibration_calibrating_flag_with_small_n():
    cal = build_calibration(_make_rubric_output(), n_team_calls=0)
    assert cal["calibrating"] is True
    assert cal["calibrating_message"] is not None
    assert "n=" in cal["calibrating_message"] or "Referenz" in cal["calibrating_message"]


def test_build_calibration_calibrating_message_is_german():
    cal = build_calibration(_make_rubric_output(), n_team_calls=5)
    assert cal["calibrating"] is True
    # Message should be in German (contains German text)
    msg = cal["calibrating_message"] or ""
    assert any(w in msg for w in ["Kalibrierung", "läuft", "Referenz", "verfügbar"])


def test_build_calibration_percentile_is_float_in_range():
    cal = build_calibration(_make_rubric_output(overall_score=50))
    assert isinstance(cal["overall_percentile"], float)
    assert 0.0 <= cal["overall_percentile"] <= 1.0


def test_build_calibration_percentile_none_when_no_score():
    rubric = _make_rubric_output(overall_score=None)
    rubric["scores"] = {"overall": None}
    cal = build_calibration(rubric)
    assert cal["overall_percentile"] is None
    assert cal["percentile_label"] is None


def test_build_calibration_praise_budget_cap():
    cal = build_calibration(_make_rubric_output())
    assert cal["praise_budget_cap"] == MAX_PRAISE_ITEMS


def test_build_calibration_top_strengths_count_within_cap():
    items = [
        {"id": f"item_{i}", "weight": float(i), "description": f"Item {i}", "dimension": "discovery"}
        for i in range(10)
    ]
    assessments = [
        {"item_id": f"item_{i}", "assessment": "yes", "cited_event_ids": [f"ev{i}"], "rationale": "OK"}
        for i in range(10)
    ]
    rubric = _make_rubric_output(assessments=assessments, items_meta=items)
    cal = build_calibration(rubric)
    assert cal["praise_items_surfaced"] <= MAX_PRAISE_ITEMS
    assert len(cal["top_strengths"]) <= MAX_PRAISE_ITEMS


def test_build_calibration_all_yes_cited_counted():
    items = [
        {"id": "A", "weight": 1.0, "description": "A", "dimension": "discovery"},
        {"id": "B", "weight": 1.0, "description": "B", "dimension": "discovery"},
        {"id": "C", "weight": 1.0, "description": "C", "dimension": "objection_handling"},
    ]
    assessments = [
        {"item_id": "A", "assessment": "yes", "cited_event_ids": ["ev1"], "rationale": ""},
        {"item_id": "B", "assessment": "yes", "cited_event_ids": ["ev2"], "rationale": ""},
        {"item_id": "C", "assessment": "partial", "cited_event_ids": ["ev3"], "rationale": ""},
    ]
    rubric = _make_rubric_output(assessments=assessments, items_meta=items)
    cal = build_calibration(rubric)
    # Only A and B are yes+cited; C is partial → not counted in praise_items_total
    assert cal["praise_items_total"] == 2


def test_build_calibration_uncited_yes_not_in_total():
    items = [{"id": "A", "weight": 1.0, "description": "A", "dimension": "discovery"}]
    assessments = [
        {"item_id": "A", "assessment": "yes", "cited_event_ids": [], "rationale": ""},
    ]
    rubric = _make_rubric_output(assessments=assessments, items_meta=items)
    cal = build_calibration(rubric)
    assert cal["praise_items_total"] == 0  # uncited yes not counted
    assert len(cal["top_strengths"]) == 0


def test_build_calibration_version_is_1():
    cal = build_calibration(_make_rubric_output())
    assert cal["version"] == 1


def test_build_calibration_eval_corpus_scores_sorted():
    """EVAL_CORPUS_SCORES must be sorted ascending for bisect to work."""
    scores = list(EVAL_CORPUS_SCORES)
    assert scores == sorted(scores), "EVAL_CORPUS_SCORES must be sorted ascending"


def test_build_calibration_team_corpus_threshold_constant():
    """TEAM_CORPUS_THRESHOLD and CALIBRATING_THRESHOLD are positive integers."""
    assert isinstance(TEAM_CORPUS_THRESHOLD, int) and TEAM_CORPUS_THRESHOLD > 0
    assert isinstance(CALIBRATING_THRESHOLD, int) and CALIBRATING_THRESHOLD > 0


# ---------------------------------------------------------------------------
# Uncertainty labels (NUM-951)
# ---------------------------------------------------------------------------


def _dim_item(item_id: str, dimension: str, weight: float = 1.0) -> dict:
    return {"id": item_id, "weight": weight, "description": item_id, "dimension": dimension}


def _dim_assessment(item_id: str, assessment: str, *, pre: str | None = None) -> dict:
    entry = {"item_id": item_id, "assessment": assessment, "cited_event_ids": ["ev"],
             "rationale": ""}
    if pre is not None:
        entry["pre_critic_assessment"] = pre
    return entry


def test_uncertainty_thin_evidence_single_item_dimension():
    """A scored dimension resting on one scorable item is flagged thin."""
    items = [_dim_item("obj1", "objection_handling")]
    assessments = [_dim_assessment("obj1", "no")]
    labels = _uncertainty_labels(
        {"objection_handling": 0}, assessments, items, []
    )
    assert labels == ["objection_handling"]


def test_uncertainty_confident_dimension_not_flagged():
    """A dimension with >= MIN scorable items and no disagreement is clean."""
    items = [_dim_item(f"d{i}", "discovery") for i in range(MIN_CONFIDENT_SCORABLE_ITEMS)]
    assessments = [_dim_assessment(f"d{i}", "yes") for i in range(MIN_CONFIDENT_SCORABLE_ITEMS)]
    labels = _uncertainty_labels({"discovery": 80}, assessments, items, [])
    assert labels == []


def test_uncertainty_unscored_items_excluded_from_count():
    """n/a + not_assessable don't count toward the evidence base."""
    items = [_dim_item("d1", "discovery"), _dim_item("d2", "discovery"),
             _dim_item("d3", "discovery")]
    assessments = [
        _dim_assessment("d1", "yes"),
        _dim_assessment("d2", "n/a"),
        _dim_assessment("d3", "not_assessable"),
    ]
    # Only one scorable item → thin.
    labels = _uncertainty_labels({"discovery": 100}, assessments, items, [])
    assert labels == ["discovery"]


def test_uncertainty_critic_clamped_dimension_flagged():
    """A clamped dimension is contested even with a thick evidence base."""
    items = [_dim_item(f"d{i}", "bant_coverage") for i in range(4)]
    assessments = [_dim_assessment(f"d{i}", "yes") for i in range(4)]
    labels = _uncertainty_labels(
        {"bant_coverage": 75}, assessments, items, ["bant_coverage"]
    )
    assert labels == ["bant_coverage"]


def test_uncertainty_critic_downgrade_majority_flagged():
    """Critic downgrading >= half a dimension's scorable items flags it."""
    items = [_dim_item(f"d{i}", "discovery") for i in range(4)]
    assessments = [
        _dim_assessment("d0", "no", pre="yes"),       # downgraded
        _dim_assessment("d1", "partial", pre="yes"),  # downgraded
        _dim_assessment("d2", "yes"),
        _dim_assessment("d3", "yes"),
    ]
    labels = _uncertainty_labels({"discovery": 50}, assessments, items, [])
    assert labels == ["discovery"]


def test_uncertainty_critic_downgrade_minority_not_flagged():
    """A single downgrade in a 4-item dimension is below the majority bar."""
    items = [_dim_item(f"d{i}", "discovery") for i in range(4)]
    assessments = [
        _dim_assessment("d0", "no", pre="yes"),  # one downgrade only
        _dim_assessment("d1", "yes"),
        _dim_assessment("d2", "yes"),
        _dim_assessment("d3", "yes"),
    ]
    labels = _uncertainty_labels({"discovery": 75}, assessments, items, [])
    assert labels == []


def test_uncertainty_unscored_dimension_never_flagged():
    """A None-scored dimension has no bar, so it is never tagged."""
    items = [_dim_item("d1", "discovery")]
    assessments = [_dim_assessment("d1", "yes")]
    labels = _uncertainty_labels({"discovery": None}, assessments, items, [])
    assert labels == []


def test_uncertainty_overall_never_flagged():
    """`overall` is excluded — no bar, never tagged even if clamped/thin."""
    items = [_dim_item("o1", "overall")]
    assessments = [_dim_assessment("o1", "no")]
    labels = _uncertainty_labels({"overall": 0}, assessments, items, ["overall"])
    assert labels == []


def test_uncertainty_labels_in_dimension_order():
    """Labels come back in fixed SCORECARD_DIMENSIONS order, deterministic."""
    items = [_dim_item("o1", "objection_handling"), _dim_item("d1", "discovery")]
    assessments = [_dim_assessment("o1", "no"), _dim_assessment("d1", "yes")]
    labels = _uncertainty_labels(
        {"discovery": 100, "objection_handling": 0}, assessments, items, []
    )
    # discovery is thin too (1 item); order must follow SCORECARD_DIMENSIONS.
    assert labels == ["discovery", "objection_handling"]
    assert labels == [d for d in SCORECARD_DIMENSIONS if d in labels]


def test_build_calibration_emits_uncertainty_labels_key():
    """The envelope always carries the key (possibly empty), never absent."""
    cal = build_calibration(_make_rubric_output())
    assert "uncertainty_labels" in cal
    assert isinstance(cal["uncertainty_labels"], list)


def test_build_calibration_uncertainty_labels_no_fabrication():
    """A thick, uncontested, scored dimension yields no spurious label."""
    items = [_dim_item(f"d{i}", "discovery") for i in range(3)]
    assessments = [_dim_assessment(f"d{i}", "yes") for i in range(3)]
    rubric = _make_rubric_output(assessments=assessments, items_meta=items)
    rubric["scores"] = {"overall": 80, "discovery": 90}
    cal = build_calibration(rubric)
    assert cal["uncertainty_labels"] == []


# ---------------------------------------------------------------------------
# Scorecard scorer integration (offline)
# ---------------------------------------------------------------------------


def test_calibration_spread_scorer_skips_v1_outputs():
    """calibration_spread scorer skips outputs without calibration key."""
    from evals.harness.scorers import calibration_spread

    outputs = {
        "f1": {"refused": False, "overall_score": 60, "calibration": None},
        "f2": {"refused": False, "overall_score": 40, "calibration": None},
    }
    result = calibration_spread(outputs)
    assert result["n_calibrated"] == 0
    assert result["degenerate"] is False


def test_calibration_spread_scorer_counts_calibrated():
    from evals.harness.scorers import calibration_spread

    cal = {"overall_percentile": 0.7, "percentile_label": "top 25%",
           "source": "eval_corpus", "calibrating": True,
           "praise_items_total": 2, "praise_items_surfaced": 2}
    outputs = {
        "f1": {"refused": False, "overall_score": 60, "calibration": cal},
        "f2": {"refused": True, "overall_score": None, "calibration": cal},
    }
    result = calibration_spread(outputs)
    assert result["n_calibrated"] == 1  # refused f2 skipped


def test_praise_budget_audit_passes_clean_output():
    from evals.harness.scorers import praise_budget_audit

    cal = {
        "praise_budget_cap": 3,
        "top_strengths": [
            {"item_id": "A", "cited_event_ids": ["ev1"]},
            {"item_id": "B", "cited_event_ids": ["ev2"]},
        ],
    }
    outputs = {"f1": {"refused": False, "overall_score": 55, "calibration": cal}}
    result = praise_budget_audit(outputs)
    assert result["audit_passed"] is True
    assert result["violations_count"] == 0


def test_praise_budget_audit_flags_over_budget():
    from evals.harness.scorers import praise_budget_audit

    cal = {
        "praise_budget_cap": 2,
        "top_strengths": [
            {"item_id": "A", "cited_event_ids": ["ev1"]},
            {"item_id": "B", "cited_event_ids": ["ev2"]},
            {"item_id": "C", "cited_event_ids": ["ev3"]},
        ],
    }
    outputs = {"f1": {"refused": False, "overall_score": 70, "calibration": cal}}
    result = praise_budget_audit(outputs)
    assert result["audit_passed"] is False
    assert any(v["kind"] == "over_budget" for v in result["violations"])


def test_praise_budget_audit_flags_uncited_strength():
    from evals.harness.scorers import praise_budget_audit

    cal = {
        "praise_budget_cap": 3,
        "top_strengths": [
            {"item_id": "A", "cited_event_ids": []},
        ],
    }
    outputs = {"f1": {"refused": False, "overall_score": 70, "calibration": cal}}
    result = praise_budget_audit(outputs)
    assert result["audit_passed"] is False
    assert any(v["kind"] == "uncited_strength" for v in result["violations"])


def test_praise_budget_audit_skips_outputs_without_calibration():
    from evals.harness.scorers import praise_budget_audit

    outputs = {"f1": {"refused": False, "overall_score": 60, "calibration": None}}
    result = praise_budget_audit(outputs)
    assert result["n_checked"] == 0
    assert result["audit_passed"] is True
