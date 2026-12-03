"""Advisory LLM judge for the NUM-1443 Doer gate — the third layer.

The deterministic scorer (``scoring.py``) matches predicted items to gold by
title token-overlap. That is the byte-reproducible floor and the ONLY input to
the gate. This judge looks at what the deterministic layer left unmatched
(``scoring.near_misses``) and adjudicates, per meeting, whether an unmatched
predicted item actually means the same thing as an unmatched gold item — a real
extraction the surface-form threshold missed, or a genuine miss/false-positive.

Cross-family ON PURPOSE: the extractor runs on the sovereign Ministral box; the
judge runs off-box on Anthropic (``CLAUDE_API_KEY``, a SEPARATE key never used by
the extractor), so a model is never grading its own family. Verdicts are
committed and a human spot-checks the judge's disagreements. They are RECORDED
alongside the scorecard, never folded into the gated precision/recall — the gate
stays offline-replayable. Same three-layer scheme as the NUM-1367 chat gate.
"""

from __future__ import annotations

import json
import os
from typing import Any

import anthropic

JUDGE_MODEL = os.getenv("DOER_EVAL_JUDGE_MODEL", "claude-sonnet-4-6")

_SYSTEM = (
    "You adjudicate a meeting-extraction eval. You are given, for one meeting, "
    "action items and decisions that an extractor produced but that a strict "
    "string matcher could NOT line up with the hand-labeled gold set, plus the "
    "unmatched gold items. For each unmatched predicted item, decide whether it "
    "means substantially the same real-world task/decision as one of the "
    "unmatched gold items (a true match the string matcher missed) or not. Judge "
    "meaning, not wording, across languages. Be conservative: only call it a "
    "match when a human reviewer would clearly agree. Respond ONLY with JSON "
    "matching the schema."
)

_SCHEMA = {
    "type": "object",
    "properties": {
        "adjudications": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["action_item", "decision"]},
                    "predicted_title": {"type": "string"},
                    "matched_gold_title": {"type": "string"},
                    "is_match": {"type": "boolean"},
                    "rationale": {"type": "string"},
                },
                "required": ["kind", "predicted_title", "is_match"],
            },
        }
    },
    "required": ["adjudications"],
}


def _titles(items: list[dict[str, Any]]) -> list[str]:
    return [str(it.get("title") or "").strip() for it in items if it.get("title")]


def _build_prompt(near: dict[str, dict[str, list[dict[str, Any]]]]) -> str:
    payload = {
        "action_items": {
            "unmatched_predicted": _titles(near["action_items"]["predicted"]),
            "unmatched_gold": _titles(near["action_items"]["gold"]),
        },
        "decisions": {
            "unmatched_predicted": _titles(near["decisions"]["predicted"]),
            "unmatched_gold": _titles(near["decisions"]["gold"]),
        },
    }
    return (
        "Unmatched items for this meeting (JSON):\n\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
        + "\n\nFor every unmatched predicted item, output one adjudication object. "
        "Set is_match=true and matched_gold_title only when it clearly corresponds "
        "to one of the unmatched gold items."
    )


def adjudicate(
    meeting_id: str, near: dict[str, dict[str, list[dict[str, Any]]]]
) -> dict[str, Any]:
    """Adjudicate one meeting's deterministic near-misses. Advisory, never gates."""
    client = anthropic.Anthropic(api_key=os.environ["CLAUDE_API_KEY"])
    resp = client.messages.create(
        model=JUDGE_MODEL,
        max_tokens=1500,
        system=_SYSTEM,
        messages=[
            {
                "role": "user",
                "content": _build_prompt(near)
                + "\n\nRespond ONLY with JSON matching this schema:\n"
                + json.dumps(_SCHEMA),
            }
        ],
    )
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    try:
        parsed = json.loads(text)
        adjudications = list(parsed.get("adjudications") or [])
        error = None
    except (ValueError, json.JSONDecodeError) as exc:
        adjudications = []
        error = f"{type(exc).__name__}: {exc}"
    return {
        "meeting_id": meeting_id,
        "judge_model": JUDGE_MODEL,
        "adjudications": adjudications,
        "raw": text,
        "error": error,
    }
