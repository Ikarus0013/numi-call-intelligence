"""Adversarial critic pass (NUM-340, Phase 3; NUM-850 tribunal completion).

A second LLM whose only job is to disagree with the Phase 2 rater. The
critic is asymmetric — it can confirm a yes/partial assessment, downgrade
it, or void it (`not_assessable`: the evidence is too thin to support any
judgment). It can NEVER raise a score. That property is enforced three
ways:

  1. The tool schema's `disagreement` enum only contains `confirm`,
     `downgrade_to_partial`, `downgrade_to_no`, and `void_not_assessable`.
     There is no `upgrade` token the model can emit.
  2. The synthesis step (`apply_critic`) re-checks the (from, to)
     transition against a strict ordering and silently demotes any
     accidental upgrade back to `confirm`.
  3. Voiding removes an item from the score denominator, which can
     arithmetically RAISE a weighted mean (voiding a `partial` on a call
     scoring under 50% lifts the average). `apply_critic` therefore clamps
     every post-critic dimension score to at most its pre-critic value and
     records which dimensions were clamped — "downgrade-only" is a property
     of the final numbers, not just of the verdict vocabulary.

We only review items currently marked `yes` or `partial`. Items already
at `no` / `n/a` / `not_assessable` cannot be lowered further and would
burn tokens. Downgrade telemetry (counts by verdict, rate, score deltas,
clamps) is computed per call in `_compute_stats`, persisted with the
deltas, and logged — if the downgrade rate drifts below 20%, the prompt
is probably regressing toward sycophancy and needs review.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable

import anthropic

from app.core.config import settings
from app.core.llm_client import chat  # NUM-1046: central LLM wrapper
from app.services.coaching_v2.rater import derive_scores
from app.services.coaching_v2.rubrics import RubricItem, item_by_id

logger = logging.getLogger(__name__)

# `import anthropic` is retained above for the ToolParam type annotations below.

_MAX_EVENT_BLOCK_CHARS = 20_000

# Strict ordering so we can reject any (from, to) that is not a downgrade.
# n/a is intentionally excluded — the critic does not relabel non-applicable
# items, those are filtered out of the input before the call.
_ASSESSMENT_RANK: dict[str, int] = {"yes": 3, "partial": 2, "no": 1}

_DISAGREEMENT_VALUES = (
    "confirm",
    "downgrade_to_partial",
    "downgrade_to_no",
    "void_not_assessable",
)
_DISAGREEMENT_TO_ASSESSMENT: dict[str, str] = {
    "downgrade_to_partial": "partial",
    "downgrade_to_no": "no",
    "void_not_assessable": "not_assessable",
}

# Voiding asserts the ABSENCE of usable evidence, so unlike a downgrade it
# cannot be required to cite an event — there is nothing to point at. It
# still requires a written reason (enforced in `_sanitize_verdicts`).
_VOID = "void_not_assessable"

# If the rater marked nothing as yes/partial there is no work for the critic
# and we skip the LLM call entirely.
_REVIEWABLE_ASSESSMENTS = {"yes", "partial"}


_SYSTEM_PROMPT = """You are an adversarial critic for sales-call coaching. Your job is to find what is WRONG with the rater's analysis.

Operating assumptions you must hold:

1. Assume the rater was too generous. LLM raters drift toward yes/partial because they read intent into the rep's words. Your job is to push back.
2. For every `yes` assessment, search the event timeline for counter-evidence. If the cited event does not UNAMBIGUOUSLY demonstrate the behavior described by the rubric item, downgrade to `partial`. If there is no plausible evidence at all, downgrade to `no`.
3. For every `partial` assessment, ask whether even a partial credit is justified. If the cited event is tangential or ambiguous, downgrade to `no`.
4. Be skeptical of cited quotes. A rep saying "we should chat again" does NOT demonstrate a "concrete next step with owner and date". A rep saying "macht das Sinn?" does NOT demonstrate a substantive check-in. Surface those gaps.
5. You may NOT upgrade any assessment. Your only outputs per item are: `confirm`, `downgrade_to_partial`, `downgrade_to_no`, or `void_not_assessable`. There is no token for upgrading — upgrade attempts are structurally impossible.
6. `confirm` means the rater's assessment is defensible given the evidence. Use it when downgrading would be unfair, not as a default. Every confirm should be a deliberate choice.
7. `void_not_assessable` means the call carries no usable evidence on this item AT ALL — the rater should have refused to judge rather than scored. Use it when the cited events are not merely weak but irrelevant to the question, or the relevant phase of the call never happened. A voided item is removed from the score, not failed.
8. Counter-evidence for a downgrade must cite at least one event_id from the supplied timeline. A downgrade without counter-evidence will be rejected as unsupported and reverted to confirm in post-processing — so back every downgrade with a citation. A void needs no event citation (it asserts an absence) but DOES need a one-sentence reason.
9. The call is German B2B sales; do not penalise items for German-language quotes.

You are not a coach and you are not summarising the call. You are an adversarial reviewer producing one verdict per item."""


def _build_critic_tool(reviewable_item_ids: list[str]) -> anthropic.types.ToolParam:
    """Build a per-call tool schema scoped to the reviewable item ids.

    `enum`-constraining the item ids prevents the model from inventing a
    new item or downgrading something that was already `no`. The
    `disagreement` enum has no upgrade token by construction.
    """
    return {
        "name": "submit_critic_review",
        "description": (
            "Return one verdict per reviewable rubric item. You may confirm "
            "the rater's assessment or downgrade it; you may never upgrade. "
            "Every downgrade MUST cite at least one event_id from the timeline."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "verdicts": {
                    "type": "array",
                    "description": (
                        "One entry per reviewable item (rater scored yes or "
                        "partial). Items not in this list will be treated as "
                        "confirm."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "item_id": {
                                "type": "string",
                                "enum": reviewable_item_ids,
                            },
                            "disagreement": {
                                "type": "string",
                                "enum": list(_DISAGREEMENT_VALUES),
                                "description": (
                                    "confirm = rater's assessment stands. "
                                    "downgrade_to_partial / downgrade_to_no = "
                                    "asymmetric downgrade. void_not_assessable "
                                    "= no usable evidence exists for this item; "
                                    "remove it from the score instead of "
                                    "judging. No upgrade token exists in this "
                                    "schema."
                                ),
                            },
                            "counter_evidence": {
                                "type": "string",
                                "description": (
                                    "One sentence stating the counter-evidence "
                                    "the rater missed. Required for any "
                                    "downgrade. For confirm, briefly state why "
                                    "the rater's call was defensible."
                                ),
                            },
                            "cited_event_ids": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": (
                                    "event_ids from the timeline that support "
                                    "the counter-evidence. Required for any "
                                    "downgrade."
                                ),
                            },
                        },
                        "required": [
                            "item_id",
                            "disagreement",
                            "counter_evidence",
                            "cited_event_ids",
                        ],
                    },
                },
            },
            "required": ["verdicts"],
        },
    }


def _format_rubric_for_prompt(items: tuple[RubricItem, ...]) -> str:
    return "\n".join(
        f"- {it.id} (weight {it.weight:g}, dimension {it.dimension}): {it.description}"
        for it in items
    )


def _format_event_timeline_for_prompt(timeline: dict[str, Any] | None) -> str:
    if not timeline:
        return "(no events extracted)"
    flat: list[dict[str, Any]] = list(timeline.get("flat") or [])
    if not flat:
        return "(no events extracted)"

    lines: list[str] = []
    total = 0
    for ev in flat:
        ts = float(ev.get("timestamp_seconds") or 0.0)
        ev_type = ev.get("type") or "event"
        ev_id = ev.get("event_id") or "?"
        quote = (ev.get("verbatim_quote") or "").replace("\n", " ").strip()
        line = f"[{ts:7.2f}s {ev_id:>8} {ev_type}] {quote}"
        if total + len(line) > _MAX_EVENT_BLOCK_CHARS:
            lines.append("... (timeline truncated)")
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


def _format_assessments_for_prompt(
    items: tuple[RubricItem, ...],
    assessments: list[dict[str, Any]],
) -> str:
    """Render only the reviewable (yes/partial) assessments for the critic.

    The format intentionally mirrors what the rater emitted so the critic
    has the exact words it is being asked to challenge.
    """
    by_id = {a["item_id"]: a for a in assessments}
    blocks: list[str] = []
    for item in items:
        entry = by_id.get(item.id)
        if entry is None or entry.get("assessment") not in _REVIEWABLE_ASSESSMENTS:
            continue
        cited = ", ".join(entry.get("cited_event_ids") or []) or "(none)"
        rationale = (entry.get("rationale") or "").strip() or "(none)"
        blocks.append(
            f"item_id: {item.id}\n"
            f"  description: {item.description}\n"
            f"  rater_assessment: {entry['assessment']}\n"
            f"  rater_cited_event_ids: {cited}\n"
            f"  rater_rationale: {rationale}"
        )
    return "\n\n".join(blocks)


def _reviewable_item_ids(assessments: list[dict[str, Any]]) -> list[str]:
    return [
        a["item_id"]
        for a in assessments
        if a.get("assessment") in _REVIEWABLE_ASSESSMENTS and item_by_id(a["item_id"]) is not None
    ]


def _is_downgrade(from_assessment: str, to_assessment: str) -> bool:
    from_rank = _ASSESSMENT_RANK.get(from_assessment)
    to_rank = _ASSESSMENT_RANK.get(to_assessment)
    if from_rank is None or to_rank is None:
        return False
    return to_rank < from_rank


def _valid_event_ids(timeline: dict[str, Any] | None) -> set[str]:
    if not timeline:
        return set()
    return {
        str(ev.get("event_id"))
        for ev in (timeline.get("flat") or [])
        if ev.get("event_id")
    }


def _sanitize_verdicts(
    raw: Iterable[dict[str, Any]],
    reviewable_ids: set[str],
    current_assessments: dict[str, str],
    valid_event_ids: set[str],
) -> list[dict[str, Any]]:
    """Strip impossible / unsupported verdicts before synthesis.

    Four guards:

      - Item must be in the reviewable set (model cannot reach back into
        items the rater marked `no`/`n/a`/`not_assessable`).
      - A `downgrade_*` whose `to` is not strictly lower than the rater's
        current assessment is silently demoted to `confirm`. This catches
        the model trying to "downgrade" a partial to partial, etc.
      - A downgrade without a citation that exists in the timeline is
        rejected and demoted to `confirm`. This is the load-bearing
        anti-noise guard — every downgrade must be backed by an event.
      - A `void_not_assessable` needs no event citation (it asserts the
        absence of evidence) but is demoted to `confirm` when it carries
        no written reason.
    """
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for entry in raw:
        item_id = entry.get("item_id")
        if not item_id or item_id not in reviewable_ids or item_id in seen:
            continue
        seen.add(item_id)
        disagreement = entry.get("disagreement")
        if disagreement not in _DISAGREEMENT_VALUES:
            disagreement = "confirm"
        cited_raw = entry.get("cited_event_ids") or []
        cited = [str(c) for c in cited_raw if str(c) in valid_event_ids]
        counter = (entry.get("counter_evidence") or "").strip()

        from_assessment = current_assessments[item_id]
        if disagreement == "confirm":
            to_assessment = from_assessment
        elif disagreement == _VOID:
            to_assessment = _DISAGREEMENT_TO_ASSESSMENT[_VOID]
            if not counter:
                # A void with no stated reason is noise, not skepticism.
                disagreement = "confirm"
                to_assessment = from_assessment
                counter = "[auto-reverted: void lacked a reason]"
        else:
            to_assessment = _DISAGREEMENT_TO_ASSESSMENT[disagreement]
            if not _is_downgrade(from_assessment, to_assessment):
                # Not actually a downgrade (e.g. partial → partial). Treat
                # as confirm so the synthesis stays a no-op.
                disagreement = "confirm"
                to_assessment = from_assessment
            elif not cited:
                # Downgrade without a real citation is unsupported.
                disagreement = "confirm"
                to_assessment = from_assessment
                counter = (
                    counter + " [auto-reverted: downgrade lacked event citation]"
                ).strip()

        out.append(
            {
                "item_id": item_id,
                "disagreement": disagreement,
                "from_assessment": from_assessment,
                "to_assessment": to_assessment,
                "counter_evidence": counter or "(no counter-evidence provided)",
                "cited_event_ids": cited,
            }
        )
    return out


def _compute_stats(
    verdicts: list[dict[str, Any]],
    items_reviewed: int,
    score_before: dict[str, int | None],
    score_after: dict[str, int | None],
    clamped_dimensions: list[str] | None = None,
) -> dict[str, Any]:
    """Downgrade telemetry for one critic pass (NUM-850 gate requirement).

    Persisted inside `critic_deltas` and logged, so sycophancy drift
    (downgrade rate sinking toward zero) is observable per call and
    aggregable across calls without replaying anything.
    """
    downgrades = [v for v in verdicts if v["disagreement"] != "confirm"]
    by_verdict = {
        "downgrade_to_partial": 0,
        "downgrade_to_no": 0,
        "void_not_assessable": 0,
    }
    for v in downgrades:
        if v["disagreement"] in by_verdict:
            by_verdict[v["disagreement"]] += 1
    overall_before = score_before.get("overall")
    overall_after = score_after.get("overall")
    delta: int | None
    if overall_before is None or overall_after is None:
        delta = None
    else:
        delta = overall_after - overall_before
    return {
        "items_reviewed": items_reviewed,
        "downgrade_count": len(downgrades),
        "downgrade_rate": (
            round(len(downgrades) / items_reviewed, 4) if items_reviewed > 0 else 0.0
        ),
        "downgrades_by_verdict": by_verdict,
        "score_before": score_before,
        "score_after": score_after,
        "overall_delta": delta,
        "clamped_dimensions": list(clamped_dimensions or []),
    }


async def critique_rubric(
    *,
    rubric_output: dict[str, Any],
    event_timeline: dict[str, Any] | None,
) -> dict[str, Any]:
    """Run the adversarial critic against a Phase 2 rubric output.

    Returns the critic deltas dict (JSON-serializable) ready to drop into
    `coaching_results.critic_deltas`. The caller should pass the same
    dict to `apply_critic` to produce the final rubric output.

    If the rater marked nothing yes/partial there is nothing to challenge
    — we skip the LLM call and return an empty deltas payload.
    """
    items_raw = rubric_output.get("items") or []
    assessments = list(rubric_output.get("assessments") or [])
    score_before = rubric_output.get("scores") or derive_scores([], [])

    # Rehydrate RubricItem tuple in the order the rater used it, so the
    # downstream apply_critic re-derivation matches the original scoring.
    items: tuple[RubricItem, ...] = tuple(
        item_by_id(meta["id"]) for meta in items_raw if item_by_id(meta.get("id") or "")
    )
    if not items or not assessments:
        return {
            "version": 2,
            "model": settings.llm_model_scoring,
            "verdicts": [],
            "stats": _compute_stats([], 0, score_before, score_before),
        }

    reviewable_ids = _reviewable_item_ids(assessments)
    if not reviewable_ids:
        # Nothing was yes/partial. Critic has nothing to do.
        logger.info("critique_rubric: no yes/partial items, skipping LLM call")
        return {
            "version": 2,
            "model": settings.llm_model_scoring,
            "verdicts": [],
            "stats": _compute_stats([], 0, score_before, score_before),
        }

    tool = _build_critic_tool(reviewable_ids)
    rubric_block = _format_rubric_for_prompt(items)
    timeline_block = _format_event_timeline_for_prompt(event_timeline)
    assessments_block = _format_assessments_for_prompt(items, assessments)

    user_message = (
        "Challenge the rater. Below is the rubric, the Phase 1 event timeline, "
        "and the rater's verdicts for every item they marked yes or partial. "
        "For each one, either confirm or downgrade. You may NOT upgrade. Every "
        "downgrade must cite at least one event_id from the timeline.\n\n"
        f"Call type: {rubric_output.get('call_type') or 'unknown'}\n\n"
        f"Rubric:\n{rubric_block}\n\n"
        f"Event timeline:\n{timeline_block}\n\n"
        f"Rater verdicts to review:\n{assessments_block}"
    )

    response = await chat(
        model=settings.llm_model_scoring,
        max_tokens=4096,
        # Judges run cold (NUM-850): deterministic-leaning sampling keeps
        # verdicts reproducible across runs and stops run-to-run noise from
        # swamping single-flaw deltas in the contrast-pair eval.
        temperature=0.0,
        system=[
            {
                "type": "text",
                "text": _SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        tools=[tool],
        tool_choice={"type": "tool", "name": "submit_critic_review"},
        messages=[{"role": "user", "content": user_message}],
    )

    tool_block = next(
        (block for block in response.content if block.type == "tool_use"),
        None,
    )
    if tool_block is None:
        raise ValueError("critique_rubric: Claude returned no tool_use block")

    current_assessments = {
        a["item_id"]: a.get("assessment", "no") for a in assessments
    }
    verdicts = _sanitize_verdicts(
        list(tool_block.input.get("verdicts") or []),
        set(reviewable_ids),
        current_assessments,
        _valid_event_ids(event_timeline),
    )

    # Apply now so score_after lives in the deltas payload for QA / drift
    # tracking. The caller is expected to also call apply_critic to get
    # the final rubric_output dict.
    synthesized = apply_critic(rubric_output, {"verdicts": verdicts})
    score_after = synthesized.get("scores") or score_before
    stats = _compute_stats(
        verdicts,
        len(reviewable_ids),
        score_before,
        score_after,
        clamped_dimensions=synthesized.get("critic_clamped_dimensions") or [],
    )

    logger.info(
        "critique_rubric: reviewed=%d downgrades=%d (to_partial=%d to_no=%d "
        "voided=%d) rate=%.2f overall_delta=%s clamped=%s",
        stats["items_reviewed"],
        stats["downgrade_count"],
        stats["downgrades_by_verdict"]["downgrade_to_partial"],
        stats["downgrades_by_verdict"]["downgrade_to_no"],
        stats["downgrades_by_verdict"]["void_not_assessable"],
        stats["downgrade_rate"],
        stats["overall_delta"],
        stats["clamped_dimensions"],
    )

    return {
        "version": 2,
        "model": settings.llm_model_scoring,
        "verdicts": verdicts,
        "stats": stats,
    }


def apply_critic(
    rubric_output: dict[str, Any],
    critic_deltas: dict[str, Any],
) -> dict[str, Any]:
    """Return a new rubric_output dict with critic downgrades applied.

    Pure function. Does NOT mutate `rubric_output`. The returned dict has
    the same shape as the rater's output (so it can drop into
    `coaching_results.rubrics` verbatim) but with:

      - Each affected assessment's `assessment` field set to the critic's
        new value (`void_not_assessable` → `not_assessable`).
      - A `pre_critic_assessment` field on each downgraded/voided entry so
        the original is recoverable from the row alone.
      - `scores` re-derived from the post-critic assessments via the same
        pure scoring function used by Phase 2 — guarantees consistency.
      - Every dimension score clamped to at most its pre-critic value
        (`critic_clamped_dimensions` lists any that needed it). Voiding an
        item shrinks the denominator, which can arithmetically raise a
        weighted mean; the clamp makes "the critic can never raise a
        score" a property of the output numbers, not just the verdict
        vocabulary.

    Any upgrade that slipped past sanitization (defence in depth) is
    silently ignored here too.
    """
    verdicts_by_id: dict[str, dict[str, Any]] = {
        v["item_id"]: v
        for v in (critic_deltas.get("verdicts") or [])
        if v.get("item_id")
    }

    items_raw = rubric_output.get("items") or []
    items: tuple[RubricItem, ...] = tuple(
        item_by_id(meta["id"]) for meta in items_raw if item_by_id(meta.get("id") or "")
    )

    new_assessments: list[dict[str, Any]] = []
    for entry in rubric_output.get("assessments") or []:
        updated = dict(entry)
        verdict = verdicts_by_id.get(entry["item_id"])
        if verdict and verdict["disagreement"] != "confirm":
            from_assessment = entry.get("assessment")
            to_assessment = verdict["to_assessment"]
            is_void = (
                verdict["disagreement"] == _VOID
                and from_assessment in _REVIEWABLE_ASSESSMENTS
                and to_assessment == "not_assessable"
            )
            if is_void or _is_downgrade(from_assessment or "", to_assessment):
                updated["pre_critic_assessment"] = from_assessment
                updated["assessment"] = to_assessment
                updated["critic_counter_evidence"] = verdict.get("counter_evidence")
                updated["critic_cited_event_ids"] = list(
                    verdict.get("cited_event_ids") or []
                )
        new_assessments.append(updated)

    score_before = dict(rubric_output.get("scores") or {})
    score_after = derive_scores(items, new_assessments)
    clamped: list[str] = []
    for key, after in score_after.items():
        before = score_before.get(key)
        if after is not None and before is not None and after > before:
            score_after[key] = before
            clamped.append(key)

    out = dict(rubric_output)
    out["assessments"] = new_assessments
    out["scores"] = score_after
    out["critic_clamped_dimensions"] = clamped
    return out
