"""Calibration v0: percentile mapping, praise budget, uncertainty labels.

NUM-852 (C6 capability).

Three responsibilities:

1. Percentile mapping — maps a rubric overall_score to its position in
   the reference distribution. At beta scale the reference is the eval
   corpus (n=9); as team calls accumulate, `build_calibration` accepts
   n_team_calls to switch the source label to "team_corpus" once the
   team corpus is large enough to be the primary prior.

2. Praise budget — enforces a count-cap + citation-required rule on
   positive (yes) assessments before they surface as UI-visible strengths.
   Ranked by item weight so the highest-signal items survive the cap.

3. Uncertainty labeling — two honesty signals. (a) Whole-call: emits
   `calibrating: true` and a German message when the reference n is below
   CALIBRATING_THRESHOLD so the UI shows small-n caveats instead of false
   precision. (b) Per-dimension (NUM-951): emits `uncertainty_labels` —
   the scorecard dimension keys whose score is genuinely low-confidence
   (thin evidence base or rater↔critic disagreement) — driving the
   ScorecardHero "unsicher" tag. Never fabricated: a confident dimension
   is simply absent from the list.

All public functions are pure (no I/O, no LLM). Unit-tested in
tests/test_calibration.py.
"""

from __future__ import annotations

import bisect

from app.services.coaching_v2.rater import UNSCORED_ASSESSMENTS

# ---------------------------------------------------------------------------
# Eval corpus prior
# ---------------------------------------------------------------------------

# V1 pipeline scores on the 9 scorable eval-corpus fixtures, committed in
# evals/baselines/v1_scorecard.json. Used as the static reference
# distribution until the team corpus exceeds TEAM_CORPUS_THRESHOLD calls.
# Sorted ascending so bisect works directly.
EVAL_CORPUS_SCORES: tuple[int, ...] = (4, 10, 22, 22, 28, 32, 38, 52, 88)

# Once this many scored team calls exist, the team corpus becomes the
# primary reference. Below this threshold the eval-corpus prior is used.
TEAM_CORPUS_THRESHOLD = 50

# Below this many reference points, emit the calibrating flag + message.
# (Could differ from TEAM_CORPUS_THRESHOLD in future; identical for now.)
CALIBRATING_THRESHOLD = 50

# ---------------------------------------------------------------------------
# Praise budget
# ---------------------------------------------------------------------------

# Maximum number of justified "yes" assessments that surface in top_strengths.
MAX_PRAISE_ITEMS = 3

# ---------------------------------------------------------------------------
# Uncertainty labels (NUM-951)
# ---------------------------------------------------------------------------

# Per-dimension bars the ScorecardHero (NUM-944) renders. The "unsicher"
# tag rides these keys only. `overall` is deliberately excluded — it has no
# bar, and a whole-call uncertainty tag would be meaningless on the hero
# number.
SCORECARD_DIMENSIONS: tuple[str, ...] = (
    "discovery",
    "objection_handling",
    "bant_coverage",
    "demo_engagement",
)

# A dimension whose score rests on fewer than this many scorable items is
# "thin evidence": the number is one observation, not a distribution. Set to
# 2 deliberately — `objection_handling` ships a single rubric item codebase
# wide, so this flags it whenever scored, reproducing the NUM-942 redline /
# NUM-932 mockup where Einwandbehandlung carries the tag.
MIN_CONFIDENT_SCORABLE_ITEMS = 2

# ---------------------------------------------------------------------------
# Percentile mapping
# ---------------------------------------------------------------------------


def score_to_percentile(score: int, reference: tuple[int, ...] | list[int]) -> float:
    """Return the fraction of reference scores strictly below `score`.

    Uses the nearest-rank (lower-end) method: percentile = count(x < score) / n.
    Returns 0.0 when the reference is empty.

    >>> score_to_percentile(50, [10, 20, 30, 40, 50, 60, 70, 80, 90])
    0.444
    """
    if not reference:
        return 0.0
    n = len(reference)
    rank = bisect.bisect_left(sorted(reference), score)
    return round(rank / n, 3)


def _percentile_label(percentile: float) -> str:
    """Human-readable label for a percentile value."""
    pct = round(percentile * 100)
    if pct >= 90:
        return "top 10%"
    elif pct >= 75:
        return "top 25%"
    elif pct >= 50:
        return "above average"
    elif pct >= 25:
        return "below average"
    else:
        return "bottom 25%"


# ---------------------------------------------------------------------------
# Praise budget enforcement
# ---------------------------------------------------------------------------


def _select_top_strengths(
    assessments: list[dict],
    items_meta: list[dict],
    *,
    max_items: int = MAX_PRAISE_ITEMS,
) -> list[dict]:
    """Return the top-`max_items` justified yes-assessments sorted by weight.

    A "justified" yes is one where:
    - assessment == "yes" (partial does not count as praise)
    - cited_event_ids is non-empty (citation invariant already enforced
      upstream by _sanitize_assessments, but we re-check here for defence
      in depth)

    Items are ranked by their weight (descending). Ties are broken by
    item_id lexicographic order for determinism.

    Returns a list of dicts with keys: item_id, description, weight,
    cited_event_ids, rationale.
    """
    weight_by_id: dict[str, float] = {
        m["id"]: float(m.get("weight") or 0.0) for m in items_meta
    }
    desc_by_id: dict[str, str] = {
        m["id"]: m.get("description") or "" for m in items_meta
    }

    justified: list[tuple[float, str, dict]] = []  # (weight, item_id, entry)
    for entry in assessments:
        if entry.get("assessment") != "yes":
            continue
        cited = list(entry.get("cited_event_ids") or [])
        if not cited:
            continue
        item_id = entry.get("item_id", "")
        weight = weight_by_id.get(item_id, 0.0)
        justified.append((weight, item_id, entry))

    # Sort descending by weight, then ascending by item_id for tie-breaking.
    justified.sort(key=lambda t: (-t[0], t[1]))

    result = []
    for weight, item_id, entry in justified[:max_items]:
        result.append(
            {
                "item_id": item_id,
                "description": desc_by_id.get(item_id, ""),
                "weight": weight,
                "cited_event_ids": list(entry.get("cited_event_ids") or []),
                "rationale": (entry.get("rationale") or "").strip(),
            }
        )
    return result


# ---------------------------------------------------------------------------
# Uncertainty labeling
# ---------------------------------------------------------------------------


def _uncertainty_labels(
    scores: dict,
    assessments: list[dict],
    items_meta: list[dict],
    clamped_dimensions: list[str],
) -> list[str]:
    """Scorecard dimension keys whose score is genuinely low-confidence.

    Two deterministic signals, both computed from the post-critic rubric
    output already passed to ``build_calibration`` — no ``critic_deltas``
    argument, no signature change, no new read API:

    1. **Thin evidence** — the dimension's score rests on fewer than
       ``MIN_CONFIDENT_SCORABLE_ITEMS`` scorable items. ``n/a`` and
       ``not_assessable`` are excluded, matching the scorer's denominator
       (`_score_for`), so a dimension that scored on one lonely item is
       flagged: one observation is a coarse measure, not a confident score.

    2. **Rater↔critic disagreement** — the critic clamped the dimension
       (`critic_clamped_dimensions`), or downgraded at least half of its
       scorable items (`pre_critic_assessment` present and changed). When
       the two independent judges contest the bulk of a dimension, its
       number is not settled.

    Only scored dimensions (score not None) among ``SCORECARD_DIMENSIONS``
    are eligible — never ``overall``, never a dimension the call type did
    not score. No fabrication: a dimension with neither signal is simply
    not listed, so the UI tag stays off (the FE reads this omit-when-absent).

    Labels are returned in ``SCORECARD_DIMENSIONS`` order for determinism.
    """
    dim_by_item: dict[str, str | None] = {
        m["id"]: m.get("dimension") for m in items_meta if m.get("id")
    }
    entry_by_item: dict[str, dict] = {
        a.get("item_id"): a for a in assessments if a.get("item_id")
    }

    scorable: dict[str, int] = {d: 0 for d in SCORECARD_DIMENSIONS}
    critic_downgraded: dict[str, int] = {d: 0 for d in SCORECARD_DIMENSIONS}
    for item_id, dim in dim_by_item.items():
        if dim not in scorable:
            continue
        entry = entry_by_item.get(item_id)
        if entry is None:
            continue
        if entry.get("assessment") in UNSCORED_ASSESSMENTS:
            continue
        scorable[dim] += 1
        pre = entry.get("pre_critic_assessment")
        if pre is not None and pre != entry.get("assessment"):
            critic_downgraded[dim] += 1

    clamped = set(clamped_dimensions or [])
    labels: list[str] = []
    for dim in SCORECARD_DIMENSIONS:
        if scores.get(dim) is None:
            continue  # not scored on this call → no bar to tag
        n = scorable[dim]
        thin = n < MIN_CONFIDENT_SCORABLE_ITEMS
        contested = dim in clamped or (n > 0 and critic_downgraded[dim] * 2 >= n)
        if thin or contested:
            labels.append(dim)
    return labels


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def build_calibration(
    rubric_output: dict,
    *,
    n_team_calls: int = 0,
) -> dict:
    """Build the calibration envelope for a completed rubric output.

    Parameters
    ----------
    rubric_output:
        The final rubric dict (post-critic). Must have ``scores``,
        ``assessments``, and ``items`` keys matching the rater/critic shape.
    n_team_calls:
        How many scored team calls exist in the team corpus. Used to decide
        whether to use the eval-corpus prior or the team corpus, and to
        determine the calibrating flag.

    Returns a JSON-serializable dict suitable for storage in
    ``coaching_results.rubrics["calibration"]`` (or its own JSONB column).
    """
    scores: dict = rubric_output.get("scores") or {}
    assessments: list[dict] = list(rubric_output.get("assessments") or [])
    items_meta: list[dict] = list(rubric_output.get("items") or [])

    overall_score: int | None = scores.get("overall")

    # ------------------------------------------------------------------
    # 1. Pick reference distribution
    # ------------------------------------------------------------------
    use_team = n_team_calls >= TEAM_CORPUS_THRESHOLD
    if use_team:
        # Team corpus not yet queryable from this pure module; the caller
        # is expected to pass the sorted team scores as well when that
        # integration is wired up. For now fall back to eval corpus.
        reference_scores = list(EVAL_CORPUS_SCORES)
        source = "team_corpus"
    else:
        reference_scores = list(EVAL_CORPUS_SCORES)
        source = "eval_corpus"

    n_reference = len(reference_scores)

    # ------------------------------------------------------------------
    # 2. Percentile mapping
    # ------------------------------------------------------------------
    if overall_score is not None:
        percentile = score_to_percentile(overall_score, reference_scores)
        label = _percentile_label(percentile)
    else:
        percentile = None
        label = None

    # ------------------------------------------------------------------
    # 3. Uncertainty labeling
    # ------------------------------------------------------------------
    calibrating = n_reference < CALIBRATING_THRESHOLD
    if calibrating:
        calibrating_message = (
            f"Kalibrierung läuft — erst {n_reference} Referenzgespräche verfügbar."
        )
    else:
        calibrating_message = None

    # ------------------------------------------------------------------
    # 4. Praise budget enforcement
    # ------------------------------------------------------------------
    yes_count = sum(
        1 for a in assessments
        if a.get("assessment") == "yes" and a.get("cited_event_ids")
    )
    top_strengths = _select_top_strengths(
        assessments, items_meta, max_items=MAX_PRAISE_ITEMS
    )

    # ------------------------------------------------------------------
    # 5. Uncertainty labels (NUM-951) — dimension keys for the "unsicher"
    #    tag. Rides the existing rubrics["calibration"] passthrough the FE
    #    already reads (omit-when-absent), so no read-API change.
    # ------------------------------------------------------------------
    uncertainty_labels = _uncertainty_labels(
        scores,
        assessments,
        items_meta,
        list(rubric_output.get("critic_clamped_dimensions") or []),
    )

    return {
        "version": 1,
        "source": source,
        "n_reference": n_reference,
        "calibrating": calibrating,
        "calibrating_message": calibrating_message,
        "overall_percentile": percentile,
        "percentile_label": label,
        "praise_budget_cap": MAX_PRAISE_ITEMS,
        "praise_items_total": yes_count,
        "praise_items_surfaced": len(top_strengths),
        "top_strengths": top_strengths,
        "uncertainty_labels": uncertainty_labels,
    }
