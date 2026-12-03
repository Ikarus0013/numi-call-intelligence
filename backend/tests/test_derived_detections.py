"""Unit tests for the derived detection layer (NUM-848).

Each detector is tested against:
  - The matching planted-flaw fixture(s): detection must fire.
  - The strong half of the corresponding contrast pair: must NOT fire (false-positive check).
  - Minimal hand-crafted timelines: unit-level control.

No LLM calls — all pure-Python deterministic logic.
"""

from __future__ import annotations

import pytest

from tests.fixtures.v3_planted_flaw_corpus import CONTRAST_PAIRS, PLANTED_FLAW_CASES
from app.services.coaching_v2.derived_detections import (
    detect_missed_objections,
    detect_no_number_named,
    detect_pain_not_quantified,
    detect_price_before_value,
    detect_unresolved_objections_at_end,
    run_derived_detections,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_PAIRS_BY_ID = {p.pair_id: p for p in CONTRAST_PAIRS}


def _tl(**buckets):
    """Build a minimal but valid timeline dict for unit tests."""
    _bucket_to_type = {
        "questions": "question", "objections": "objection", "claims": "claim",
        "buying_signals": "buying_signal", "commitments": "commitment",
        "pain_points": "pain_point", "stakeholder_mentions": "stakeholder_mention",
        "competitor_mentions": "competitor_mention", "pricing_mentions": "pricing_mention",
    }
    events_by_type = {k: list(v) for k, v in buckets.items()}
    flat = []
    for key, evs in events_by_type.items():
        ev_type = _bucket_to_type.get(key, key)
        for ev in evs:
            flat.append({"type": ev_type, **ev})
    flat.sort(key=lambda e: float(e.get("timestamp_seconds") or 0.0))
    return {"version": 1, "events_by_type": events_by_type, "flat": flat}


def _obj(eid, t, quote, *, ack=True, addressed=True, resolved=False, otype="price"):
    return {
        "event_id": eid, "timestamp_seconds": t, "verbatim_quote": quote,
        "objection_type": otype, "acknowledged_by_rep": ack,
        "addressed": addressed, "resolved": resolved,
    }


def _claim(eid, t, quote, *, quantified=False, claim_type="feature"):
    return {
        "event_id": eid, "timestamp_seconds": t, "verbatim_quote": quote,
        "claim_type": claim_type, "quantified": quantified,
    }


def _pain(eid, t, quote):
    return {"event_id": eid, "timestamp_seconds": t, "verbatim_quote": quote}


def _pricing(eid, t, quote, *, anchored=False, who="prospect"):
    return {
        "event_id": eid, "timestamp_seconds": t, "verbatim_quote": quote,
        "anchored_to_value": anchored, "who_initiated": who,
    }


# ---------------------------------------------------------------------------
# detect_missed_objections
# ---------------------------------------------------------------------------


class TestDetectMissedObjections:

    def test_fires_on_fp_de_01(self):
        """FP_DE_01: budget objection acknowledged=False at 4:27."""
        timeline = PLANTED_FLAW_CASES["FP_DE_01"].timeline
        findings = detect_missed_objections(timeline)
        assert len(findings) == 1
        assert findings[0]["detection_type"] == "missed_objection"
        assert "fp01_obj1" in findings[0]["cited_event_ids"]

    def test_fires_on_fp_de_06(self):
        """FP_DE_06: DSGVO objection is also missed."""
        timeline = PLANTED_FLAW_CASES["FP_DE_06"].timeline
        findings = detect_missed_objections(timeline)
        assert any(f["detection_type"] == "missed_objection" for f in findings)

    def test_fires_on_fp_de_17_demo_moment(self):
        """FP_DE_17: the demo-moment fixture — missed objection at exactly 14:32."""
        timeline = PLANTED_FLAW_CASES["FP_DE_17"].timeline
        findings = detect_missed_objections(timeline)
        assert len(findings) >= 1
        assert findings[0]["detection_type"] == "missed_objection"
        ts = findings[0]["metadata"]["timestamp_seconds"]
        assert abs(float(ts) - 872.0) < 2.0, f"Expected ~872s, got {ts}"

    def test_no_false_positive_on_cp_01_strong(self):
        """CP_01 strong: objection acknowledged — must not fire."""
        strong = _PAIRS_BY_ID["CP_01"].strong_timeline
        assert not detect_missed_objections(strong)

    def test_no_false_positive_on_cp_06_strong(self):
        """CP_06 strong: DSGVO objection acknowledged — must not fire."""
        strong = _PAIRS_BY_ID["CP_06"].strong_timeline
        assert not detect_missed_objections(strong)

    def test_no_false_positive_on_cp_14_strong(self):
        """CP_14 strong: FP_DE_17 objection acknowledged — must not fire."""
        strong = _PAIRS_BY_ID["CP_14"].strong_timeline
        assert not detect_missed_objections(strong)

    def test_empty_timeline(self):
        assert not detect_missed_objections(_tl())

    def test_acknowledged_not_flagged(self):
        assert not detect_missed_objections(_tl(
            objections=[_obj("o1", 60.0, "Quote", ack=True)]
        ))

    def test_unacknowledged_flagged(self):
        findings = detect_missed_objections(_tl(
            objections=[_obj("o1", 60.0, "Quote", ack=False)]
        ))
        assert len(findings) == 1
        assert findings[0]["cited_event_ids"] == ["o1"]
        assert findings[0]["severity"] == "critical"

    def test_only_flags_unacknowledged_among_mixed(self):
        findings = detect_missed_objections(_tl(
            objections=[
                _obj("o1", 60.0, "OK", ack=True),
                _obj("o2", 120.0, "Missed", ack=False),
                _obj("o3", 180.0, "Also missed", ack=False),
            ]
        ))
        assert len(findings) == 2
        cited = {eid for f in findings for eid in f["cited_event_ids"]}
        assert "o1" not in cited
        assert "o2" in cited
        assert "o3" in cited


# ---------------------------------------------------------------------------
# detect_unresolved_objections_at_end
# ---------------------------------------------------------------------------


class TestDetectUnresolvedEnd:

    def test_fires_on_fp_de_14(self):
        """FP_DE_14: privacy objection acknowledged but not resolved."""
        timeline = PLANTED_FLAW_CASES["FP_DE_14"].timeline
        findings = detect_unresolved_objections_at_end(timeline)
        assert len(findings) >= 1
        assert findings[0]["detection_type"] == "unresolved_objection_at_end"
        assert "fp14_obj1" in findings[0]["cited_event_ids"]

    def test_fires_on_fp_de_13(self):
        """FP_DE_13: budget objection acknowledged=True, resolved=False."""
        timeline = PLANTED_FLAW_CASES["FP_DE_13"].timeline
        findings = detect_unresolved_objections_at_end(timeline)
        assert any(f["detection_type"] == "unresolved_objection_at_end" for f in findings)

    def test_no_false_positive_on_cp_11_strong(self):
        """CP_11 strong: objection resolved — must not fire."""
        strong = _PAIRS_BY_ID["CP_11"].strong_timeline
        assert not detect_unresolved_objections_at_end(strong)

    def test_missed_objection_does_not_trigger_unresolved(self):
        """acknowledged=False → missed_objection only, not unresolved_end."""
        tl = _tl(objections=[_obj("o1", 60.0, "Q", ack=False, resolved=False)])
        assert not detect_unresolved_objections_at_end(tl)

    def test_acknowledged_resolved_not_flagged(self):
        tl = _tl(objections=[_obj("o1", 60.0, "Q", ack=True, resolved=True)])
        assert not detect_unresolved_objections_at_end(tl)

    def test_acknowledged_unresolved_flagged(self):
        findings = detect_unresolved_objections_at_end(_tl(
            objections=[_obj("o1", 60.0, "Q", ack=True, resolved=False)]
        ))
        assert len(findings) == 1
        assert findings[0]["cited_event_ids"] == ["o1"]
        assert findings[0]["severity"] == "high"

    def test_fp_de_01_does_not_trigger(self):
        """FP_DE_01 objection has acknowledged=False — unresolved_end must not fire."""
        timeline = PLANTED_FLAW_CASES["FP_DE_01"].timeline
        assert not detect_unresolved_objections_at_end(timeline)

    def test_empty_timeline(self):
        assert not detect_unresolved_objections_at_end(_tl())


# ---------------------------------------------------------------------------
# detect_pain_not_quantified
# ---------------------------------------------------------------------------


class TestDetectPainNotQuantified:

    def test_fires_on_fp_de_15(self):
        """FP_DE_15: two pain points, all claims unquantified."""
        timeline = PLANTED_FLAW_CASES["FP_DE_15"].timeline
        findings = detect_pain_not_quantified(timeline)
        assert len(findings) == 1
        assert findings[0]["detection_type"] == "pain_not_quantified"
        pain_ids = {e["event_id"] for e in timeline["events_by_type"]["pain_points"]}
        assert pain_ids.issubset(set(findings[0]["cited_event_ids"]))

    def test_fires_on_fp_de_02(self):
        """FP_DE_02: pain points present, all claims unquantified."""
        timeline = PLANTED_FLAW_CASES["FP_DE_02"].timeline
        findings = detect_pain_not_quantified(timeline)
        assert len(findings) == 1

    def test_no_false_positive_on_cp_12_strong(self):
        """CP_12 strong: quantified ROI claim added — must not fire."""
        strong = _PAIRS_BY_ID["CP_12"].strong_timeline
        assert not detect_pain_not_quantified(strong)

    def test_no_false_positive_on_cp_02_strong(self):
        """CP_02 strong: quantified claim in FP_DE_02 — must not fire."""
        strong = _PAIRS_BY_ID["CP_02"].strong_timeline
        assert not detect_pain_not_quantified(strong)

    def test_no_pain_no_finding(self):
        assert not detect_pain_not_quantified(_tl(
            claims=[_claim("c1", 100.0, "Some claim")]
        ))

    def test_pain_with_quantified_claim_no_finding(self):
        assert not detect_pain_not_quantified(_tl(
            pain_points=[_pain("pp1", 60.0, "Pain")],
            claims=[_claim("c1", 120.0, "Saves 4h", quantified=True)],
        ))

    def test_pain_no_claims_flagged(self):
        findings = detect_pain_not_quantified(_tl(
            pain_points=[_pain("pp1", 60.0, "Pain")]
        ))
        assert len(findings) == 1
        assert "pp1" in findings[0]["cited_event_ids"]

    def test_pain_all_unquantified_flagged(self):
        findings = detect_pain_not_quantified(_tl(
            pain_points=[_pain("pp1", 60.0, "Pain"), _pain("pp2", 90.0, "More pain")],
            claims=[_claim("c1", 120.0, "Vague"), _claim("c2", 150.0, "Also vague")],
        ))
        assert len(findings) == 1
        assert findings[0]["metadata"]["pain_point_count"] == 2

    def test_empty_timeline(self):
        assert not detect_pain_not_quantified(_tl())


# ---------------------------------------------------------------------------
# detect_price_before_value
# ---------------------------------------------------------------------------


class TestDetectPriceBeforeValue:

    def test_fires_on_fp_de_16(self):
        """FP_DE_16: price asked at 3:52 before any quantified claim."""
        timeline = PLANTED_FLAW_CASES["FP_DE_16"].timeline
        findings = detect_price_before_value(timeline)
        assert len(findings) >= 1
        assert findings[0]["detection_type"] == "price_before_value"

    def test_no_false_positive_on_cp_13_strong(self):
        """CP_13 strong: quantified ROI claim at 1:40 precedes price at 3:52."""
        strong = _PAIRS_BY_ID["CP_13"].strong_timeline
        assert not detect_price_before_value(strong)

    def test_fp_de_03_no_false_positive(self):
        """FP_DE_03: quantified ROI claim at 195s precedes pricing at 480s."""
        timeline = PLANTED_FLAW_CASES["FP_DE_03"].timeline
        assert not detect_price_before_value(timeline)

    def test_price_before_any_value_flagged(self):
        findings = detect_price_before_value(_tl(
            pricing_mentions=[_pricing("pr1", 60.0, "500 EUR", anchored=False)],
            claims=[_claim("c1", 120.0, "Some feature")],
        ))
        assert len(findings) == 1
        assert "pr1" in findings[0]["cited_event_ids"]

    def test_price_after_quantified_value_not_flagged(self):
        assert not detect_price_before_value(_tl(
            claims=[_claim("c1", 60.0, "Saves 4h", quantified=True)],
            pricing_mentions=[_pricing("pr1", 120.0, "500 EUR", anchored=False)],
        ))

    def test_anchored_pricing_not_flagged(self):
        assert not detect_price_before_value(_tl(
            pricing_mentions=[_pricing("pr1", 60.0, "500 EUR worth it", anchored=True)]
        ))

    def test_no_pricing_no_finding(self):
        assert not detect_price_before_value(_tl(
            claims=[_claim("c1", 100.0, "Good claim", quantified=True)]
        ))

    def test_no_claims_no_value_flagged(self):
        findings = detect_price_before_value(_tl(
            pricing_mentions=[_pricing("pr1", 60.0, "500 EUR")]
        ))
        assert len(findings) == 1
        assert findings[0]["metadata"]["first_value_claim_seconds"] is None

    def test_empty_timeline(self):
        assert not detect_price_before_value(_tl())


# ---------------------------------------------------------------------------
# detect_no_number_named
# ---------------------------------------------------------------------------


class TestDetectNoNumberNamed:

    def test_fires_on_fp_de_02(self):
        """FP_DE_02: all three claims are unquantified."""
        timeline = PLANTED_FLAW_CASES["FP_DE_02"].timeline
        findings = detect_no_number_named(timeline)
        assert len(findings) == 1
        assert findings[0]["detection_type"] == "no_number_named"

    def test_fires_on_fp_de_07(self):
        """FP_DE_07: demo with no ROI/number claims."""
        timeline = PLANTED_FLAW_CASES["FP_DE_07"].timeline
        findings = detect_no_number_named(timeline)
        assert len(findings) == 1

    def test_fires_on_fp_de_15(self):
        """FP_DE_15: all claims unquantified."""
        timeline = PLANTED_FLAW_CASES["FP_DE_15"].timeline
        findings = detect_no_number_named(timeline)
        assert len(findings) == 1

    def test_no_false_positive_on_cp_02_strong(self):
        """CP_02 strong: one quantified ROI claim added."""
        strong = _PAIRS_BY_ID["CP_02"].strong_timeline
        assert not detect_no_number_named(strong)

    def test_no_false_positive_on_cp_07_strong(self):
        """CP_07 strong: concrete customer ROI added."""
        strong = _PAIRS_BY_ID["CP_07"].strong_timeline
        assert not detect_no_number_named(strong)

    def test_no_false_positive_on_cp_12_strong(self):
        """CP_12 strong: quantified claim added to FP_DE_15."""
        strong = _PAIRS_BY_ID["CP_12"].strong_timeline
        assert not detect_no_number_named(strong)

    def test_no_claims_flagged(self):
        tl = _tl(questions=[{"event_id": "q1", "timestamp_seconds": 10.0,
                              "verbatim_quote": "Question?"}])
        assert len(detect_no_number_named(tl)) == 1

    def test_all_unquantified_claims_flagged(self):
        findings = detect_no_number_named(_tl(
            claims=[
                _claim("c1", 60.0, "Vague A"),
                _claim("c2", 120.0, "Vague B"),
            ]
        ))
        assert len(findings) == 1
        # Unquantified claims are cited as evidence
        assert "c1" in findings[0]["cited_event_ids"]
        assert "c2" in findings[0]["cited_event_ids"]

    def test_one_quantified_claim_no_finding(self):
        assert not detect_no_number_named(_tl(
            claims=[
                _claim("c1", 60.0, "Saves 4h", quantified=True),
                _claim("c2", 120.0, "Also good", quantified=False),
            ]
        ))

    def test_empty_timeline(self):
        assert len(detect_no_number_named(_tl())) == 1

    def test_fp_de_17_not_flagged(self):
        """FP_DE_17 has quantified claims (40% ramp reduction, 100% vs 5% coverage)."""
        timeline = PLANTED_FLAW_CASES["FP_DE_17"].timeline
        assert not detect_no_number_named(timeline)


# ---------------------------------------------------------------------------
# run_derived_detections (aggregated)
# ---------------------------------------------------------------------------


class TestRunDerivedDetections:

    def test_returns_list(self):
        assert isinstance(run_derived_detections(_tl()), list)

    def test_sorted_by_detection_type(self):
        tl = _tl(
            objections=[_obj("o1", 60.0, "Q", ack=False)],
            pain_points=[_pain("pp1", 30.0, "Pain")],
        )
        findings = run_derived_detections(tl)
        types = [f["detection_type"] for f in findings]
        assert types == sorted(types)

    def test_fp_de_01_catches_missed_and_no_number_and_pain(self):
        """FP_DE_01: missed objection + no quantified claim + pain present."""
        timeline = PLANTED_FLAW_CASES["FP_DE_01"].timeline
        types = {f["detection_type"] for f in run_derived_detections(timeline)}
        assert "missed_objection" in types
        assert "no_number_named" in types
        assert "pain_not_quantified" in types

    def test_fp_de_17_catches_only_missed_objection(self):
        """FP_DE_17 has quantified claims and no pricing — only missed_objection fires."""
        timeline = PLANTED_FLAW_CASES["FP_DE_17"].timeline
        types = {f["detection_type"] for f in run_derived_detections(timeline)}
        assert "missed_objection" in types
        assert "no_number_named" not in types

    def test_fp_de_16_catches_price_before_value_and_no_number(self):
        """FP_DE_16: pricing before value + all claims unquantified."""
        timeline = PLANTED_FLAW_CASES["FP_DE_16"].timeline
        types = {f["detection_type"] for f in run_derived_detections(timeline)}
        assert "price_before_value" in types
        assert "no_number_named" in types

    def test_empty_timeline_only_no_number(self):
        """Empty timeline: only no_number_named fires (no claims at all)."""
        findings = run_derived_detections(_tl())
        types = [f["detection_type"] for f in findings]
        assert types == ["no_number_named"]

    def test_all_detectors_independent(self):
        """Each detection fires independently from the others."""
        tl = _tl(
            objections=[_obj("o1", 50.0, "Missed", ack=False)],
            pain_points=[_pain("pp1", 60.0, "Pain")],
            pricing_mentions=[_pricing("pr1", 70.0, "500 EUR", anchored=False)],
        )
        types = {f["detection_type"] for f in run_derived_detections(tl)}
        assert "missed_objection" in types
        assert "pain_not_quantified" in types
        assert "price_before_value" in types
        assert "no_number_named" in types
