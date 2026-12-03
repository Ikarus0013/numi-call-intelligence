"""V3 triage ranking + score-context primitives (NUM-862, D3 + D5).

Pure functions only — no I/O, no LLM, no session. The API layer
(`app/api/triage.py`, `app/api/calls.py`) feeds these from the database;
keeping the ranking math here makes determinism mechanically testable
over fixture corpora (the D5 done-when).

Ranking composite (D5): weights are backend constants the UI never
sees. Changing a weight must never require UI work — the row's `reason`
payload carries display text (`label`), not weight internals.
"""

from __future__ import annotations

from typing import Any

from app.services.coaching_v2.calibration import (
    CALIBRATING_THRESHOLD,
    EVAL_CORPUS_SCORES,
    TEAM_CORPUS_THRESHOLD,
    _percentile_label,
    score_to_percentile,
)

# ---------------------------------------------------------------------------
# Composite weights (backend-owned, D5)
# ---------------------------------------------------------------------------

WEIGHT_UNRESOLVED_OBJECTION = 3.0
WEIGHT_MISSED_BUYING_SIGNAL = 2.5
WEIGHT_UNCONDITIONED_DISCOUNT = 2.0
WEIGHT_CRITIC_DOWNGRADE = 1.5

# Percentile bands: a call in the bottom quartile of the team gets more
# triage attention than one merely below median. Raw-score bands are the
# fallback while percentile is null (reference unusable / calibrating).
PERCENTILE_BANDS: tuple[tuple[float, float], ...] = ((0.25, 2.0), (0.50, 1.0))
RAW_SCORE_BANDS: tuple[tuple[int, float], ...] = ((30, 2.0), (50, 1.0))


# ---------------------------------------------------------------------------
# Score-context (D3)
# ---------------------------------------------------------------------------

_BIN_COUNT = 10


def select_reference(team_scores: list[int]) -> tuple[list[int], str]:
    """Pick the reference distribution: team corpus once it is large
    enough to be the primary prior, the static eval corpus before that.

    There is deliberately no "mixed" source — calibration v0 switches at
    TEAM_CORPUS_THRESHOLD, never blends (D3).
    """
    if len(team_scores) >= TEAM_CORPUS_THRESHOLD:
        return sorted(team_scores), "team_corpus"
    return list(EVAL_CORPUS_SCORES), "eval_corpus"


def build_score_context(
    overall_score: int | None, team_scores: list[int]
) -> dict[str, Any]:
    """Build the GET /calls/{id}/score-context response body.

    Bins are 10 fixed-width decades over 0–100; a score of exactly 100
    lands in the last bin. `percentile` is a 0–1 float and null when the
    call has no v3 overall score. The UI must trust `calibrating` rather
    than re-deriving any n-threshold (threshold is backend-owned).
    """
    reference, source = select_reference(team_scores)
    n = len(reference)

    bins = []
    for i in range(_BIN_COUNT):
        lo, hi = i * 10, i * 10 + 10
        if i == _BIN_COUNT - 1:
            count = sum(1 for s in reference if lo <= s <= hi)
        else:
            count = sum(1 for s in reference if lo <= s < hi)
        bins.append({"lo": lo, "hi": hi, "count": count})

    if overall_score is not None and n > 0:
        percentile: float | None = score_to_percentile(overall_score, reference)
        percentile_label: str | None = _percentile_label(percentile)
    else:
        percentile = None
        percentile_label = None

    calibrating = n < CALIBRATING_THRESHOLD
    calibrating_message = (
        f"Kalibrierung läuft — erst {n} Referenzgespräche verfügbar."
        if calibrating
        else None
    )

    return {
        "bins": bins,
        "percentile": percentile,
        "percentile_label": percentile_label,
        "n": n,
        "source": source,
        "calibrating": calibrating,
        "calibrating_message": calibrating_message,
    }


# ---------------------------------------------------------------------------
# Triage ranking (D5)
# ---------------------------------------------------------------------------


def _flat_events(event_timeline: dict[str, Any] | None, ev_type: str) -> list[dict]:
    """Events of one type from the timeline's chronological flat view."""
    if not event_timeline:
        return []
    return [e for e in event_timeline.get("flat") or [] if e.get("type") == ev_type]


def _de_count(n: int, singular: str, plural: str) -> str:
    return f"1 {singular}" if n == 1 else f"{n} {plural}"


def triage_components(
    event_timeline: dict[str, Any] | None,
    critic_deltas: dict[str, Any] | None,
    *,
    overall_score: int | None,
    percentile: float | None,
) -> list[dict[str, Any]]:
    """Compute the composite's components for one call.

    Returns a list of component dicts, each carrying its weighted
    `contribution` plus the reason payload pieces (`label`, `event_id`,
    `item_id`). Order in the returned list is the fixed tie-break
    priority for reason selection.
    """
    components: list[dict[str, Any]] = []

    unresolved = [
        e for e in _flat_events(event_timeline, "objection")
        if e.get("resolved") is False
    ]
    if unresolved:
        components.append({
            "key": "unresolved_objections",
            "contribution": WEIGHT_UNRESOLVED_OBJECTION * len(unresolved),
            "label": _de_count(
                len(unresolved), "ungelöster Einwand", "ungelöste Einwände"
            ),
            "event_id": unresolved[0].get("event_id"),
            "item_id": None,
        })

    missed = [
        e for e in _flat_events(event_timeline, "buying_signal")
        if e.get("rep_response") == "missed"
    ]
    if missed:
        components.append({
            "key": "missed_buying_signals",
            "contribution": WEIGHT_MISSED_BUYING_SIGNAL * len(missed),
            "label": _de_count(
                len(missed), "verpasstes Kaufsignal", "verpasste Kaufsignale"
            ),
            "event_id": missed[0].get("event_id"),
            "item_id": None,
        })

    unconditioned = [
        e for e in _flat_events(event_timeline, "discount_moment")
        if e.get("conditioned") is False
    ]
    if unconditioned:
        components.append({
            "key": "unconditioned_discounts",
            "contribution": WEIGHT_UNCONDITIONED_DISCOUNT * len(unconditioned),
            "label": _de_count(
                len(unconditioned),
                "Rabatt ohne Gegenleistung",
                "Rabatte ohne Gegenleistung",
            ),
            "event_id": unconditioned[0].get("event_id"),
            "item_id": None,
        })

    stats = (critic_deltas or {}).get("stats") or {}
    downgrade_count = int(stats.get("downgrade_count") or 0)
    if downgrade_count > 0:
        # Representative downgrade: first downgraded verdict in stored
        # order. Every rendered downgrade is guaranteed counter-evidence
        # citations server-side (critic invariant), so cited_event_ids[0]
        # exists on real data; fall back to None defensively.
        first_downgrade = next(
            (
                v for v in (critic_deltas or {}).get("verdicts") or []
                if str(v.get("disagreement", "")).startswith("downgrade")
            ),
            None,
        )
        cited = (first_downgrade or {}).get("cited_event_ids") or []
        components.append({
            "key": "critic_downgrades",
            "contribution": WEIGHT_CRITIC_DOWNGRADE * downgrade_count,
            "label": _de_count(
                downgrade_count,
                "vom Kritiker herabgestufte Bewertung",
                "vom Kritiker herabgestufte Bewertungen",
            ),
            "event_id": cited[0] if cited else None,
            "item_id": (first_downgrade or {}).get("item_id"),
        })

    # Percentile band, raw-score fallback while percentile is null (D5).
    if percentile is not None:
        for threshold, points in PERCENTILE_BANDS:
            if percentile < threshold:
                components.append({
                    "key": "score_band",
                    "contribution": points,
                    "label": (
                        "Score im unteren Viertel des Teams"
                        if threshold == 0.25
                        else "Score unter dem Team-Median"
                    ),
                    "event_id": None,
                    "item_id": None,
                })
                break
    elif overall_score is not None:
        for threshold, points in RAW_SCORE_BANDS:
            if overall_score < threshold:
                components.append({
                    "key": "score_band",
                    "contribution": points,
                    "label": f"Score unter {threshold} von 100",
                    "event_id": None,
                    "item_id": None,
                })
                break

    return components


def _build_reason(components: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick the dominant component as the row's reason payload.

    Max contribution wins; ties resolve by the fixed component order in
    `triage_components` (list order), keeping the choice deterministic.
    """
    if not components:
        return None
    best = max(components, key=lambda c: c["contribution"])
    reason: dict[str, Any] = {
        "label": best["label"],
        "event_id": best["event_id"],
    }
    if best.get("item_id"):
        reason["item_id"] = best["item_id"]
    return reason


def rank_triage_candidates(
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Rank triage candidates by composite, descending.

    Each candidate dict needs: `call_id` (str), `overall_score`
    (int | None), `percentile` (float | None), `event_timeline`,
    `critic_deltas`. Extra keys pass through untouched so the API layer
    can attach row metadata before ranking.

    Deterministic: same inputs → same order. Ties break on `call_id`
    ascending.
    """
    scored = []
    for cand in candidates:
        components = triage_components(
            cand.get("event_timeline"),
            cand.get("critic_deltas"),
            overall_score=cand.get("overall_score"),
            percentile=cand.get("percentile"),
        )
        composite = sum(c["contribution"] for c in components)
        stats = (cand.get("critic_deltas") or {}).get("stats") or {}
        scored.append({
            **{
                k: v
                for k, v in cand.items()
                if k not in ("event_timeline", "critic_deltas", "overall_score", "percentile")
            },
            "score": cand.get("overall_score"),
            "percentile": cand.get("percentile"),
            "downgrade_count": int(stats.get("downgrade_count") or 0),
            "reason": _build_reason(components),
            "_composite": composite,
        })

    scored.sort(key=lambda r: (-r["_composite"], str(r["call_id"])))
    for rank, row in enumerate(scored, start=1):
        row["rank"] = rank
        del row["_composite"]
    return scored
