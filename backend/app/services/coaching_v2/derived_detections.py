"""Derived detections: second-order findings from the grounded event stream (NUM-848).

Deterministic functions over the event timeline produced by Phase 1. No LLM
calls — pure logic over structured events. Each finding cites the underlying
event_ids so the citation chain propagates downstream.

Detection taxonomy
------------------
missed_objection            — objection with acknowledged_by_rep=False
unresolved_objection_at_end — objection acknowledged but not resolved by call end
pain_not_quantified         — pain points present; no quantified claim in entire call
price_before_value          — pricing mention before any quantified claim established
no_number_named             — no quantified claim anywhere in the call
"""

from __future__ import annotations

from typing import Any


def _fmt_ts(seconds: float | int | None) -> str:
    """Format timestamp seconds as M:SS."""
    if seconds is None:
        return "?"
    total = int(float(seconds))
    return f"{total // 60}:{total % 60:02d}"


def detect_missed_objections(timeline: dict[str, Any]) -> list[dict[str, Any]]:
    """Flag every objection the rep did not acknowledge.

    An objection is missed when acknowledged_by_rep=False — the prospect
    raised a buying-risk statement and the rep gave no response within the call.
    """
    objections = (timeline.get("events_by_type") or {}).get("objections") or []
    findings = []
    for obj in objections:
        if not obj.get("acknowledged_by_rep"):
            findings.append({
                "detection_type": "missed_objection",
                "severity": "critical",
                "summary": (
                    f"Objection at {_fmt_ts(obj.get('timestamp_seconds'))} was not "
                    f"acknowledged by the rep."
                ),
                "cited_event_ids": [obj["event_id"]],
                "metadata": {
                    "objection_type": obj.get("objection_type"),
                    "addressed": obj.get("addressed"),
                    "timestamp_seconds": obj.get("timestamp_seconds"),
                },
            })
    return findings


def detect_unresolved_objections_at_end(timeline: dict[str, Any]) -> list[dict[str, Any]]:
    """Flag objections acknowledged but not resolved before call end.

    Distinct from missed_objection: the rep acknowledged the concern but the
    prospect never verbally accepted the response — the objection is in limbo
    at call close.
    """
    objections = (timeline.get("events_by_type") or {}).get("objections") or []
    findings = []
    for obj in objections:
        if obj.get("acknowledged_by_rep") and not obj.get("resolved"):
            findings.append({
                "detection_type": "unresolved_objection_at_end",
                "severity": "high",
                "summary": (
                    f"Objection at {_fmt_ts(obj.get('timestamp_seconds'))} was "
                    f"acknowledged but not resolved before the call ended."
                ),
                "cited_event_ids": [obj["event_id"]],
                "metadata": {
                    "objection_type": obj.get("objection_type"),
                    "addressed": obj.get("addressed"),
                    "timestamp_seconds": obj.get("timestamp_seconds"),
                },
            })
    return findings


def detect_pain_not_quantified(timeline: dict[str, Any]) -> list[dict[str, Any]]:
    """Flag calls where pain points were mentioned but no quantified claim followed.

    If the rep never backed the prospect's pain with a specific number (hours
    saved, % improvement, revenue impact), the value case is asserted without
    evidence.
    """
    ebt = timeline.get("events_by_type") or {}
    pain_points = ebt.get("pain_points") or []
    claims = ebt.get("claims") or []

    if not pain_points:
        return []
    if any(c.get("quantified") for c in claims):
        return []

    return [
        {
            "detection_type": "pain_not_quantified",
            "severity": "high",
            "summary": (
                f"{len(pain_points)} pain point(s) mentioned but no quantified "
                f"value claim was made anywhere in the call."
            ),
            "cited_event_ids": [pp["event_id"] for pp in pain_points],
            "metadata": {
                "pain_point_count": len(pain_points),
                "claim_count": len(claims),
            },
        }
    ]


def detect_price_before_value(timeline: dict[str, Any]) -> list[dict[str, Any]]:
    """Flag pricing mentions that occur before any quantified value claim.

    When price is raised before a quantified ROI is established, the rep
    negotiates from weakness. Pricing events with anchored_to_value=True are
    excluded — the model already confirmed value was stated in that turn.
    """
    flat = timeline.get("flat") or []

    quantified_claim_times = sorted(
        float(e["timestamp_seconds"])
        for e in flat
        if e.get("type") == "claim" and e.get("quantified")
    )
    first_value_ts = quantified_claim_times[0] if quantified_claim_times else None

    findings = []
    for ev in flat:
        if ev.get("type") != "pricing_mention":
            continue
        if ev.get("anchored_to_value"):
            continue
        pm_ts = float(ev.get("timestamp_seconds") or 0.0)
        if first_value_ts is None or pm_ts < first_value_ts:
            suffix = (
                f" First quantified claim appears at {_fmt_ts(first_value_ts)}."
                if first_value_ts is not None
                else " No quantified value claim exists in the call."
            )
            findings.append({
                "detection_type": "price_before_value",
                "severity": "high",
                "summary": (
                    f"Price discussed at {_fmt_ts(pm_ts)} before any quantified "
                    f"value claim was established." + suffix
                ),
                "cited_event_ids": [ev["event_id"]],
                "metadata": {
                    "pricing_timestamp_seconds": pm_ts,
                    "first_value_claim_seconds": first_value_ts,
                    "who_initiated": ev.get("who_initiated"),
                },
            })

    return findings


def detect_no_number_named(timeline: dict[str, Any]) -> list[dict[str, Any]]:
    """Flag calls where no quantified figure was ever stated.

    If no claim carries quantified=True, the rep made no concrete number
    claim anywhere in the call — no hours saved, no %, no EUR figure.
    """
    claims = (timeline.get("events_by_type") or {}).get("claims") or []

    if any(c.get("quantified") for c in claims):
        return []

    return [
        {
            "detection_type": "no_number_named",
            "severity": "high",
            "summary": (
                "No quantified claim was made anywhere in the call. "
                "Rep made no statement with a specific number, percentage, or price."
            ),
            "cited_event_ids": [c["event_id"] for c in claims],
            "metadata": {
                "claim_count": len(claims),
                "all_unquantified": True,
            },
        }
    ]


def run_derived_detections(timeline: dict[str, Any]) -> list[dict[str, Any]]:
    """Run all derived detections over the event timeline.

    Returns findings sorted by detection_type. Caller persists onto
    coaching_results.derived_findings.
    """
    all_findings: list[dict[str, Any]] = []
    all_findings.extend(detect_missed_objections(timeline))
    all_findings.extend(detect_unresolved_objections_at_end(timeline))
    all_findings.extend(detect_pain_not_quantified(timeline))
    all_findings.extend(detect_price_before_value(timeline))
    all_findings.extend(detect_no_number_named(timeline))
    return sorted(all_findings, key=lambda f: f["detection_type"])
