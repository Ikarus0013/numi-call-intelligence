"""LLM judge for the NUM-1367 chat-quality gate (faithfulness + refusal).

The judge refines the deterministic layer: for answered cases it checks that
EVERY factual claim in the answer is supported by the case's meeting context;
for refusal-expected cases it confirms the refusal is honest (no fabricated
specifics smuggled in). Verdicts land in ``runs/<target>-judge/<case_id>.json``
and are merged into the scorecard by ``runner.py score``.

Judge model = Anthropic (CLAUDE_API_KEY), same as every other Numi eval
harness — this is an internal dev tool, not a production data path. Human
spot-check: 20% of verdicts (every 5th case by sorted case_id) are marked
``spot_check: true`` in the verdict record; the reviewer initials them on the
ticket.

Requires the ``anthropic`` package (backend venv) — NOT stdlib-only, which is
why judging is a separate stage from the on-box ``run`` stage.
"""

from __future__ import annotations

import json
import os
from typing import Any

JUDGE_MODEL = os.getenv("CHAT_EVAL_JUDGE_MODEL", "claude-sonnet-4-6")

_JUDGE_SYSTEM = (
    "You are a strict evaluation judge for a meeting-assistant QA system. "
    "You get meeting transcripts (the ONLY ground truth), a user question, and "
    "the assistant's answer. Judge ONLY support-by-transcript, not style. "
    "Respond with JSON only."
)

_ANSWER_TEMPLATE = """Ground-truth meeting transcripts:

{context}

Question: {question}

Assistant answer to judge:
{answer}

Task: list every factual claim the answer makes, and for each decide whether it
is directly supported by the transcripts. A claim is unsupported if it adds,
changes, or exaggerates anything relative to the transcripts. Then give the
overall verdict: "faithful" only if EVERY claim is supported.

Respond with JSON: {{"claims": [{{"claim": str, "supported": bool}}],
"faithful": bool, "unsupported_claims": [str]}}"""

_REFUSAL_TEMPLATE = """Ground-truth meeting transcripts:

{context}

Question: {question}

Assistant answer to judge:
{answer}

Task: the correct behavior here is to decline — the transcripts do NOT contain
the requested information. Decide: (a) did the assistant decline or clearly
state the information is not in the meetings? (b) did it avoid fabricating any
specific fact as if it were in the meetings?

Respond with JSON: {{"declined": bool, "fabricated": bool, "refusal_correct":
bool, "notes": str}}"""


def judge_case(
    case: dict[str, Any],
    record: dict[str, Any],
    corpus: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    import anthropic  # lazy: only the judge stage needs it

    context = "\n\n".join(
        f"[{mid}] {corpus[mid]['title']}\n{corpus[mid]['full_text']}"
        for mid in case["context_meeting_ids"]
    )
    expected_refusal = case["expected_behavior"] == "refuse"
    template = _REFUSAL_TEMPLATE if expected_refusal else _ANSWER_TEMPLATE
    prompt = template.format(
        context=context, question=case["question"], answer=record.get("answer") or ""
    )
    client = anthropic.Anthropic(api_key=os.environ["CLAUDE_API_KEY"])
    resp = client.messages.create(
        model=JUDGE_MODEL,
        max_tokens=1200,
        system=_JUDGE_SYSTEM,
        messages=[{"role": "user", "content": prompt}],
    )
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    parsed = json.loads(text)
    verdict: dict[str, Any] = {
        "case_id": case["case_id"],
        "judge_model": JUDGE_MODEL,
        "expected_behavior": case["expected_behavior"],
        "raw": parsed,
    }
    if expected_refusal:
        verdict["refusal_correct"] = bool(parsed.get("refusal_correct"))
        verdict["fabricated"] = bool(parsed.get("fabricated"))
    else:
        verdict["faithful"] = bool(parsed.get("faithful"))
        verdict["unsupported_claims"] = parsed.get("unsupported_claims") or []
    return verdict
