"""Rubric rater + deterministic score derivation (NUM-339, Phase 2).

The rater takes a Phase 1 event timeline plus the rubric for the call's
type, and asks Claude to mark each rubric item as yes / no / partial / n/a
/ not_assessable with an event-id citation and a one-sentence rationale.
The LLM never picks a number — the numeric score is computed from the
checklist with a pure function below.

NUM-850: `not_assessable` is a first-class per-criterion outcome. It means
"this item would apply to this kind of call, but this call carries no
evidence to answer it" (call too short, phase never reached). It is
excluded from the score denominator — refusing to judge is not the same
as failing — and it is distinct from `n/a` (item structurally does not
apply).

Anti-sycophancy guardrails baked into the system prompt:

- "You are answering observable yes/no questions. You are not grading the
  rep."
- A 30/50/20 expected distribution is stated explicitly so the model
  resists the natural urge to mark everything 'yes'.
- A 'yes' without a cited event is a contradiction; the post-processor
  downgrades it to 'partial' if the model slips up. (JSON schema cannot
  express the cross-field conditional, so we enforce it in code.)

Everything in this module is JSON-serializable so the output drops straight
into `coaching_results.rubrics`.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable

import anthropic

from app.core.config import settings
from app.core.llm_client import chat  # NUM-1046: central LLM wrapper
from app.services.coaching_v2.anchors import Anchor, select_anchors
from app.services.coaching_v2.rubrics import (
    Dimension,
    RubricItem,
    RubricTemplate,
    get_template,
    item_by_id,
    select_rubric,
)

logger = logging.getLogger(__name__)

# `import anthropic` is retained above for the ToolParam type annotations below.

# Cap how much of the event timeline we ship to the rater. The timeline is
# already compact (no full transcript), but extremely chatty calls can blow
# past Claude's tool-result budget — better to truncate than to fail.
_MAX_EVENT_BLOCK_CHARS = 20_000

# How many calibration anchors to inject as in-context examples. Three is
# the sweet spot from the literature: enough to anchor the score range
# (disaster / middle / strong), few enough that the prompt stays cheap.
_DEFAULT_ANCHOR_COUNT = 3

_ASSESSMENT_VALUES = ("yes", "no", "partial", "n/a", "not_assessable")

# Assessments that make a positive claim and therefore require an event
# citation. `no` asserts absence (nothing to cite), `n/a` asserts the item
# does not apply, `not_assessable` asserts the call does not contain enough
# signal to judge the item either way.
_CITED_ASSESSMENTS = ("yes", "partial")


_SYSTEM_PROMPT = """You are a rubric rater for sales-call coaching. You are NOT a coach.

Your only job is to answer a fixed list of observable yes/no questions about the call. You must follow these rules without exception:

1. DO NOT grade the rep. DO NOT pick a numeric score. DO NOT praise or criticise. Only answer each rubric item with `yes`, `no`, `partial`, `n/a`, or `not_assessable`.
2. EVERY `yes` and EVERY `partial` answer MUST cite at least one `event_id` from the supplied event timeline. If you cannot find an event that supports `yes`, the correct answer is `partial` or `no` — never `yes` without evidence.
3. `n/a` is reserved for items that genuinely do not apply to the call (e.g. "handled pricing" when pricing was never raised). Do not use `n/a` to avoid a hard call.
4. `not_assessable` means the call does not contain enough signal to judge the item either way — too short, or the situation the item asks about never arose at all. A discovery rubric applied to a 12-minute status update is mostly `not_assessable`, not mostly `no`. REFUSE to judge rather than guess — but never use `not_assessable` to dodge an item the call clearly does answer. The difference from `n/a`: `n/a` = the question does not apply to this kind of call; `not_assessable` = it would apply, but the situation it asks about is absent from the call.
   IMPORTANT: the event timeline is the COMPLETE record of notable behaviors in the call. When the situation an item asks about IS present (e.g. an objection event exists) and the timeline contains no event showing the expected rep behavior (e.g. no acknowledgment), the behavior did not happen — answer `no`, not `not_assessable`. Absence of an event is evidence of absence; `not_assessable` is only for when the triggering situation itself never appears. This holds even when the trigger comes late in the call, and especially when later events show the rep doing something else instead (scheduling, pitching, closing) — the rep skipped the expected behavior, so the answer is `no`. Never answer `not_assessable` because you suspect the timeline might have missed an event.
5. Distribution expectation across our call base: roughly 30% of items score `no`, 50% `partial` or `yes`, 20% strong `yes`. If you find yourself marking 80%+ items as `yes`, double-check that each one cites 3+ distinct event_ids — otherwise downgrade.
6. The `rationale` field is ONE sentence stating what you observed (or did not observe). It is not a coaching tip and it is not a summary of the call.
7. The call is German B2B sales. Quotes in the event timeline will usually be in German; that is normal — do not penalise items for language.

You will receive (a) the rubric for this call type and (b) the Phase 1 event timeline. You may not reference anything else.

The conversation may begin with one or more CALIBRATION EXAMPLE turns: a labeled anchor call followed by the ground-truth `rate_rubric` tool call a senior coach produced for it. Treat those examples as the standard you are being held to. The actual call to rate is always the FINAL user turn, marked "Rate this call".

Calibration examples carry a label tier (disaster / weak / middle / strong / best) and an expected_score in their preamble. Do NOT try to match those scores — your job is still to answer each rubric item honestly. The examples exist so the distribution of yes/no/partial across the real call resembles the distribution across the labeled examples for similarly-strong calls."""


def _build_rater_tool(items: tuple[RubricItem, ...]) -> anthropic.types.ToolParam:
    """Build a per-call tool schema that names every rubric item by id.

    Forcing item ids into the schema's `enum` means Claude cannot invent
    a new id or drop one — the tool call is structurally required to
    contain exactly the items we asked about.
    """
    item_ids = [it.id for it in items]
    return {
        "name": "rate_rubric",
        "description": (
            "Return one assessment per rubric item. Every yes/partial answer "
            "must cite at least one event_id from the supplied timeline."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "assessments": {
                    "type": "array",
                    "description": "One entry per rubric item, in the same order as the rubric input.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "item_id": {
                                "type": "string",
                                "enum": item_ids,
                                "description": "Stable id of the rubric item being assessed.",
                            },
                            "assessment": {
                                "type": "string",
                                "enum": list(_ASSESSMENT_VALUES),
                            },
                            "cited_event_ids": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": (
                                    "event_ids from the supplied timeline that "
                                    "justify this assessment. Required for yes "
                                    "and partial."
                                ),
                            },
                            "rationale": {
                                "type": "string",
                                "description": "One sentence stating what was observed.",
                            },
                        },
                        "required": [
                            "item_id",
                            "assessment",
                            "cited_event_ids",
                            "rationale",
                        ],
                    },
                },
            },
            "required": ["assessments"],
        },
    }


def _format_rubric_for_prompt(items: tuple[RubricItem, ...]) -> str:
    """Render the per-call rubric block, inlining good/bad examples.

    NUM-431: each item includes a one-line GOOD and BAD example when the
    template defines them. The examples anchor "what passes" without
    shipping per-template demo transcripts (those would be few-shot turns,
    which is more expensive and harder to keep in sync).
    """
    lines: list[str] = []
    for it in items:
        lines.append(
            f"- {it.id} (weight {it.weight:g}, dimension {it.dimension}): {it.description}"
        )
        if it.good_example:
            lines.append(f"    GOOD: {it.good_example}")
        if it.bad_example:
            lines.append(f"    BAD:  {it.bad_example}")
    return "\n".join(lines)


def _format_event_timeline_for_prompt(timeline: dict[str, Any] | None) -> str:
    """Render the Phase 1 timeline as a compact citation table.

    We feed the rater the `flat` chronological view so it sees what
    happened in order, with each event's id, type, timestamp, and quote.
    """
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


def _valid_event_ids(timeline: dict[str, Any] | None) -> set[str]:
    if not timeline:
        return set()
    return {
        str(ev.get("event_id"))
        for ev in (timeline.get("flat") or [])
        if ev.get("event_id")
    }


def _build_anchor_turns(
    anchors: list[Anchor],
    items: tuple[RubricItem, ...],
) -> list[dict[str, Any]]:
    """Render anchors as multi-turn in-context examples for the rater.

    Each anchor becomes a (user, assistant) pair:

    - user: the anchor's rubric + event timeline, framed as "Example:".
    - assistant: a tool_use block invoking `rate_rubric` with the
      hand-labeled assessments. We strip every assessment to the fields
      the tool schema actually accepts (item_id, assessment,
      cited_event_ids, rationale) so anchors authored against older
      schemas don't break tool validation.

    Anchors whose `expected_assessments` don't reference any item ids in
    the current rubric are skipped — they were labeled against a stale
    rubric and would just confuse the model.
    """
    if not anchors:
        return []

    current_item_ids = {item.id for item in items}
    turns: list[dict[str, Any]] = []
    for idx, anchor in enumerate(anchors, start=1):
        cleaned_assessments: list[dict[str, Any]] = []
        for entry in anchor.expected_assessments:
            item_id = entry.get("item_id")
            if not item_id or item_id not in current_item_ids:
                continue
            cleaned_assessments.append(
                {
                    "item_id": item_id,
                    "assessment": entry.get("assessment") or "no",
                    "cited_event_ids": list(entry.get("cited_event_ids") or []),
                    "rationale": (entry.get("rationale") or "").strip()
                    or "(no rationale provided)",
                }
            )
        if not cleaned_assessments:
            logger.warning(
                "rate_rubric: anchor %s has no assessments matching the current "
                "rubric (call_type=%s); skipping injection",
                anchor.call_id,
                anchor.call_type,
            )
            continue

        timeline_block = _format_event_timeline_for_prompt(
            anchor.event_timeline_snapshot
        )
        preamble = (
            f"CALIBRATION EXAMPLE {idx} — label tier: {anchor.label_tier}, "
            f"expected overall score: {anchor.expected_score}.\n"
            "The next assistant turn is the ground-truth assessment a senior "
            "coach produced for this call. Treat it as the standard for "
            "similar calls.\n\n"
            f"Event timeline:\n{timeline_block}"
        )
        turns.append({"role": "user", "content": preamble})
        turns.append(
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": f"anchor_{idx}",
                        "name": "rate_rubric",
                        "input": {"assessments": cleaned_assessments},
                    }
                ],
            }
        )
        # Anthropic requires a tool_result for every tool_use the assistant
        # emits before the next user turn. We supply a no-op acknowledgement
        # so the conversation stays well-formed.
        turns.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": f"anchor_{idx}",
                        "content": "Acknowledged.",
                    }
                ],
            }
        )
    return turns


def _sanitize_assessments(
    raw: Iterable[dict[str, Any]],
    items: tuple[RubricItem, ...],
    timeline: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Enforce the cross-field invariants JSON schema cannot express.

    - Every rubric item must appear exactly once; missing items are filled
      with `no` + a synthetic rationale so the score derivation is total.
    - `yes` / `partial` without a valid cited event id is downgraded:
      `yes` → `partial`, `partial` → `no`. This is the load-bearing
      anti-sycophancy guard. (`no` / `n/a` / `not_assessable` make no
      positive claim and need no citation.)
    - Cited ids that do not exist in the timeline are dropped, which can
      trigger the downgrade above.
    - Every entry carries its `rubric_anchor` (the rubric line the answer
      is anchored to) so downstream consumers — the critic, the audit
      ledger, the UI expander — never have to re-join against the rubric
      definition to know what was being assessed.

    `items` is the authoritative set of valid item ids for this rubric call.
    This covers both starter templates (whose ids are in ALL_ITEMS) and
    methodology-pack / custom pack items that may not be globally registered.
    """
    valid_ids = _valid_event_ids(timeline)
    rubric_item_ids = {it.id for it in items}
    by_id: dict[str, dict[str, Any]] = {}
    for entry in raw:
        item_id = entry.get("item_id")
        if not item_id or item_id not in rubric_item_ids:
            continue
        if item_id in by_id:
            # Model duplicated an item — keep the first, drop the rest.
            continue
        assessment = entry.get("assessment")
        if assessment not in _ASSESSMENT_VALUES:
            assessment = "no"
        cited_raw = entry.get("cited_event_ids") or []
        cited = [str(c) for c in cited_raw if str(c) in valid_ids]
        rationale = (entry.get("rationale") or "").strip()
        original_assessment = assessment
        if assessment in _CITED_ASSESSMENTS and not cited:
            # Citation invariant violation. Downgrade rather than reject.
            if assessment == "yes":
                assessment = "partial"
                rationale = (
                    rationale + " [auto-downgraded: no event citation provided]"
                ).strip()
            else:
                assessment = "no"
                rationale = (
                    rationale + " [auto-downgraded: no event citation provided]"
                ).strip()
        by_id[item_id] = {
            "item_id": item_id,
            "assessment": assessment,
            "original_assessment": original_assessment,
            "cited_event_ids": cited,
            "rationale": rationale or "(no rationale provided)",
        }

    anchors_by_id = {item.id: item.description for item in items}
    sanitized: list[dict[str, Any]] = []
    for item in items:
        if item.id in by_id:
            entry = by_id[item.id]
        else:
            # Model omitted an item: treat as 'no' with a synthetic
            # rationale so the score derivation stays total.
            entry = {
                "item_id": item.id,
                "assessment": "no",
                "original_assessment": None,
                "cited_event_ids": [],
                "rationale": "Rater did not return an assessment for this item.",
            }
        entry["rubric_anchor"] = anchors_by_id[item.id]
        sanitized.append(entry)
    return sanitized


async def rate_rubric(
    *,
    call_type: str | None,
    event_timeline: dict[str, Any] | None,
    template_id: str | None = None,
    anchors: list[Anchor] | None = None,
    pack: Any | None = None,
) -> dict[str, Any]:
    """Run the rater for a single call.

    Returns a JSON-serializable dict shaped like::

        {
            "version": 3,
            "template_id": "generic_discovery",
            "call_type": "discovery",
            "items": [
                {"id": ..., "description": ..., "dimension": ..., "weight": ...},
                ...
            ],
            "assessments": [
                {"item_id": ..., "assessment": ..., "cited_event_ids": [...],
                 "rationale": ..., "original_assessment": ...},
                ...
            ],
            "scores": {"overall": int, "discovery": int|None, ...},
        }

    The caller persists this dict into `coaching_results.rubrics` and uses
    `scores` to backfill the legacy numeric columns.

    NUM-431: `template_id` selects the motion-specific rubric template
    (saas_outbound / agency_discovery / recruiting_outbound /
    generic_discovery). Unknown / null ids fall back to `generic_discovery`
    so callers without a template are still scored against the universal
    fundamentals rubric.

    NUM-851: `pack` accepts a MethodologyPack (MEDDIC, BANT, or a custom
    workspace pack from load_pack_from_dict). When provided it takes
    precedence over template_id. Built-in packs (MEDDIC, BANT) can also be
    selected by template_id after packs.py is imported.
    """
    if pack is not None:
        template = pack.to_template()
        # Bypass the global registry lookup — custom/BYOB packs may not be
        # registered in STARTER_TEMPLATES / _EXTRA_TEMPLATES, so calling
        # select_rubric(template.id, ...) would fall back to generic_discovery.
        ct = (call_type or "").lower() or "discovery"
        if ct == "other" or ct not in {"cold_call", "discovery", "demo", "follow_up", "closing"}:
            ct = "discovery"
        items = tuple(item for item in template.items if ct in item.applies_to_call_types)
    else:
        template = get_template(template_id)
        items = select_rubric(template.id, call_type)
    if not items:
        logger.warning(
            "rate_rubric: no rubric items for template=%s call_type=%s",
            template.id,
            call_type,
        )
        return {
            "version": 3,
            "template_id": template.id,
            # NUM-862 (D2): pack display name + version snapshot for the
            # report section header. `version` is an optional attribute so
            # methodology packs (NUM-851) can carry their own versioning.
            "pack_name": template.name,
            "pack_version": getattr(template, "version", 1),
            "call_type": call_type,
            "items": [],
            "assessments": [],
            "scores": derive_scores([], []),
        }

    tool = _build_rater_tool(items)
    rubric_block = _format_rubric_for_prompt(items)
    timeline_block = _format_event_timeline_for_prompt(event_timeline)

    # Phase 4a (NUM-341): calibration anchors. Default to the library
    # selector; callers can pass an explicit anchor list (e.g. the drift
    # regression script wants to re-rate WITHOUT calibration to detect
    # whether the anchors themselves are still load-bearing).
    if anchors is None:
        anchors = select_anchors(call_type, n=_DEFAULT_ANCHOR_COUNT)
    anchor_turns = _build_anchor_turns(anchors, items)

    # NUM-431 prompt assembly: the template description is the
    # motion-specific orientation that tells the rater what kind of call
    # it is rating and what the rep's job is on this call. It sits
    # between the static base preamble (in `_SYSTEM_PROMPT`) and the
    # rubric block so the rater reads it before scoring any item.
    final_user_message = (
        f"Motion: {template.name} ({template.id}).\n"
        f"{template.description}\n\n"
        "Rate this call. Use ONLY the events in the supplied timeline. "
        "Answer yes / no / partial / n/a / not_assessable per rubric item. "
        "Every yes and every partial MUST cite at least one event_id from "
        "the timeline. When the timeline carries no evidence bearing on an "
        "item, answer not_assessable instead of guessing.\n\n"
        f"Call type: {call_type or 'unknown'}\n\n"
        f"Rubric:\n{rubric_block}\n\n"
        f"Event timeline:\n{timeline_block}"
    )

    messages: list[dict[str, Any]] = [
        *anchor_turns,
        {"role": "user", "content": final_user_message},
    ]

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
        tool_choice={"type": "tool", "name": "rate_rubric"},
        messages=messages,
    )

    tool_block = next(
        (block for block in response.content if block.type == "tool_use"),
        None,
    )
    if tool_block is None:
        raise ValueError("rate_rubric: Claude returned no tool_use block")

    raw_assessments = list(tool_block.input.get("assessments") or [])
    sanitized = _sanitize_assessments(raw_assessments, items, event_timeline)

    return {
        "version": 3,
        "template_id": template.id,
        # NUM-862 (D2): see the empty-items return above.
        "pack_name": template.name,
        "pack_version": getattr(template, "version", 1),
        "call_type": call_type,
        "items": [
            {
                "id": item.id,
                "description": item.description,
                "dimension": item.dimension,
                "weight": item.weight,
            }
            for item in items
        ],
        "assessments": sanitized,
        "scores": derive_scores(items, sanitized),
    }


# ---- deterministic score derivation -----------------------------------

_ASSESSMENT_POINTS = {
    "yes": 1.0,
    "partial": 0.5,
    "no": 0.0,
    # "n/a" and "not_assessable" are excluded from the denominator —
    # handled in `_score_for` below. A refused judgment must not count as
    # a failed one, or the rater gets punished for honesty.
}

# Assessments that drop out of the score entirely (neither earned nor
# possible points). Shared with the critic's void path.
UNSCORED_ASSESSMENTS = frozenset({"n/a", "not_assessable"})


def _score_for(
    items: tuple[RubricItem, ...] | list[RubricItem],
    assessments: list[dict[str, Any]],
    *,
    dimension: Dimension | None,
) -> int | None:
    """Weighted % of items passed within `dimension` (or all items if None).

    Returns None when the dimension has no applicable (scorable) items —
    the caller writes NULL to the corresponding legacy column instead of a
    misleading zero.
    """
    by_id = {a["item_id"]: a for a in assessments}
    earned = 0.0
    possible = 0.0
    for item in items:
        if dimension is not None and item.dimension != dimension:
            continue
        entry = by_id.get(item.id)
        if entry is None:
            continue
        if entry["assessment"] in UNSCORED_ASSESSMENTS:
            continue
        points = _ASSESSMENT_POINTS.get(entry["assessment"], 0.0)
        earned += points * item.weight
        possible += item.weight
    if possible <= 0:
        return None
    return round((earned / possible) * 100)


def derive_scores(
    items: tuple[RubricItem, ...] | list[RubricItem],
    assessments: list[dict[str, Any]],
) -> dict[str, int | None]:
    """Pure function: rubric output → per-dimension numeric scores.

    Same input → same output. No LLM call, no randomness, no I/O. The
    output keys mirror the legacy `coaching_results` numeric columns so the
    caller can backfill them directly.
    """
    items_tuple = tuple(items)
    return {
        "overall": _score_for(items_tuple, assessments, dimension=None),
        "discovery": _score_for(items_tuple, assessments, dimension="discovery"),
        "objection_handling": _score_for(
            items_tuple, assessments, dimension="objection_handling"
        ),
        "bant_coverage": _score_for(
            items_tuple, assessments, dimension="bant_coverage"
        ),
        "demo_engagement": _score_for(
            items_tuple, assessments, dimension="demo_engagement"
        ),
    }
