"""Score audit ledger (NUM-850, L4 tribunal completion).

One JSON-serializable record per call that answers, for every rubric
criterion: which evidence was cited, which rubric line it was scored
against, what the rater said, what the post-processor mechanically
enforced, what the critic did, and how the final number was derived.

The ledger is a pure function of artifacts the pipeline already produces
(the pre-critic rater output, the critic deltas, the post-critic final
output) — it adds no new judgment, it only makes the existing decision
chain inspectable. It persists to `coaching_results.score_audit_ledger`
and is the data source for the UI's per-score audit-trail expander.

Everything here must stay deterministic: same inputs → byte-identical
ledger. The eval gate replays ledger construction from committed run
records to prove it.
"""

from __future__ import annotations

from typing import Any

from app.services.coaching_v2.rater import _ASSESSMENT_POINTS, UNSCORED_ASSESSMENTS

LEDGER_VERSION = 1


def _rater_block(entry: dict[str, Any]) -> dict[str, Any]:
    """The rater's decision plus any mechanical (non-LLM) intervention.

    `original_assessment` differs from `assessment` only when the
    post-rater sanitizer enforced the citation invariant (uncited yes →
    partial, uncited partial → no). That intervention is part of the
    audit trail: the number the user sees was changed by code, not by a
    model, and the ledger says so explicitly.
    """
    original = entry.get("original_assessment")
    assessment = entry.get("assessment")
    intervention = None
    if original is None:
        intervention = "filled_missing_as_no" if assessment == "no" else None
    elif original != assessment:
        intervention = f"auto_downgraded_uncited_{original}_to_{assessment}"
    return {
        "assessment": assessment,
        "original_assessment": original,
        "cited_event_ids": list(entry.get("cited_event_ids") or []),
        "rationale": entry.get("rationale"),
        "mechanical_intervention": intervention,
    }


def _critic_block(
    item_id: str,
    critic_deltas: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """The critic's verdict for this item, or None if it was not reviewed.

    Items the rater marked no / n/a / not_assessable never reach the
    critic; their critic block is None, which the UI renders as "not
    challenged — nothing to defend".
    """
    if not critic_deltas:
        return None
    for verdict in critic_deltas.get("verdicts") or []:
        if verdict.get("item_id") == item_id:
            return {
                "verdict": verdict.get("disagreement"),
                "from_assessment": verdict.get("from_assessment"),
                "to_assessment": verdict.get("to_assessment"),
                "counter_evidence": verdict.get("counter_evidence"),
                "cited_event_ids": list(verdict.get("cited_event_ids") or []),
            }
    return None


def build_audit_ledger(
    *,
    rater_output: dict[str, Any],
    critic_deltas: dict[str, Any] | None = None,
    final_output: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the per-call score audit ledger.

    `rater_output` is the pre-critic Phase 2 payload, `final_output` the
    post-`apply_critic` payload (defaults to `rater_output` when the
    critic pass was skipped or failed — the ledger still exists, with
    every critic block None).
    """
    final = final_output or rater_output
    items_meta = list(rater_output.get("items") or [])
    rater_by_id = {
        a.get("item_id"): a for a in (rater_output.get("assessments") or [])
    }
    final_by_id = {
        a.get("item_id"): a for a in (final.get("assessments") or [])
    }

    entries: list[dict[str, Any]] = []
    not_assessable_count = 0
    na_count = 0
    mechanical_interventions = 0
    for meta in items_meta:
        item_id = meta.get("id")
        rater_entry = rater_by_id.get(item_id) or {}
        final_entry = final_by_id.get(item_id) or rater_entry
        final_assessment = final_entry.get("assessment")
        weight = float(meta.get("weight") or 1.0)
        scored = final_assessment not in UNSCORED_ASSESSMENTS
        if final_assessment == "not_assessable":
            not_assessable_count += 1
        elif final_assessment == "n/a":
            na_count += 1
        rater_block = _rater_block(rater_entry)
        if rater_block["mechanical_intervention"]:
            mechanical_interventions += 1
        entries.append(
            {
                "item_id": item_id,
                "rubric_anchor": rater_entry.get("rubric_anchor")
                or meta.get("description"),
                "dimension": meta.get("dimension"),
                "weight": weight,
                "rater": rater_block,
                "critic": _critic_block(item_id, critic_deltas),
                "final_assessment": final_assessment,
                "scored": scored,
                "points_earned": (
                    _ASSESSMENT_POINTS.get(final_assessment or "", 0.0) * weight
                    if scored
                    else None
                ),
                "points_possible": weight if scored else None,
            }
        )

    critic_stats = (critic_deltas or {}).get("stats")
    return {
        "version": LEDGER_VERSION,
        "template_id": rater_output.get("template_id"),
        "call_type": rater_output.get("call_type"),
        "entries": entries,
        "scores": {
            "pre_critic": dict(rater_output.get("scores") or {}),
            "final": dict(final.get("scores") or {}),
            "clamped_dimensions": list(
                final.get("critic_clamped_dimensions") or []
            ),
        },
        "telemetry": {
            "items_total": len(entries),
            "scored_items": sum(1 for e in entries if e["scored"]),
            "not_assessable_count": not_assessable_count,
            "na_count": na_count,
            "rater_mechanical_interventions": mechanical_interventions,
            "critic": critic_stats,
        },
    }
