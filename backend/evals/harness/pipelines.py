"""Pipeline adapters: name -> async callable(EvalFixture) -> normalized output.

Every adapter returns the same normalized dict so scorers are pipeline-
agnostic. V3 layers plug in by registering a new adapter; nothing else in
the harness changes.

Normalized output shape::

    {
      "refused": bool,
      "refusal_reason": str | None,
      "overall_score": int | None,        # None iff refused
      "dimension_scores": {str: int},
      "summary": str,
      "strengths": [str],
      "improvements": [str],
      "issue_tags": [str],
      "citations": [{"kind": str, "quote": str, "timestamp_seconds": float|None}],
      "calibration": dict | None,         # NUM-852; None for v1 (no calibration pass)
      "raw": dict,                        # raw tool input / pipeline payload
    }

The v1 adapter mirrors the LLM request of the production pipeline in
app/services/coaching.py byte-for-byte (same prompts, tool schema, model,
max_tokens, transcript truncation). tests/test_harness.py pins the
template against the production source so silent drift fails CI.
"""

from __future__ import annotations

from .fixtures import EvalFixture

# Must match the f-string in app/services/coaching.py::analyze_call.
# Pinned by a source-inspection test in evals/tests/test_harness.py.
V1_USER_TEMPLATE = (
    "Analyze this German B2B {type_label} transcript and provide coaching feedback:\n\n"
)
V1_MODEL = "claude-sonnet-4-6"
V1_MAX_TOKENS = 1024


async def run_v1(fixture: EvalFixture) -> dict:
    """Run the production V1 coaching analysis on a fixture transcript.

    Imports app.services.coaching lazily so replay mode (CI) never needs
    the app import chain or an API key.
    """
    from app.services import coaching

    transcript = fixture.full_text[: coaching._MAX_TRANSCRIPT_CHARS]
    system_prompt = coaching._get_system_prompt(fixture.call_type)
    type_label = coaching._CALL_TYPE_LABELS.get(fixture.call_type or "other", "sales call")

    # NUM-1046: coaching now calls the central llm_client wrapper. The eval
    # live pipeline mirrors the production call through the same seam.
    response = await coaching.chat(
        model=V1_MODEL,
        max_tokens=V1_MAX_TOKENS,
        system=[
            {
                "type": "text",
                "text": system_prompt,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        tools=[coaching._COACHING_TOOL],
        tool_choice={"type": "tool", "name": "submit_coaching_analysis"},
        messages=[
            {
                "role": "user",
                "content": V1_USER_TEMPLATE.format(type_label=type_label) + transcript,
            }
        ],
    )

    tool_block = next(
        (block for block in response.content if block.type == "tool_use"), None
    )
    if tool_block is None:
        raise ValueError("Claude returned no tool_use block")
    raw = dict(tool_block.input)

    return {
        # V1 structurally cannot refuse: the tool call is forced and has no
        # not-assessable escape hatch. Refusal correctness for v1 is
        # therefore measured, not assumed — it shows up as recall 0.
        "refused": False,
        "refusal_reason": None,
        "overall_score": raw.get("overall_score"),
        "dimension_scores": {
            "objection_handling": raw.get("objection_handling_score"),
            "discovery": raw.get("discovery_score"),
        },
        "summary": raw.get("summary", ""),
        "strengths": list(raw.get("strengths") or []),
        "improvements": list(raw.get("improvements") or []),
        "issue_tags": list(raw.get("issue_tags") or []),
        # V1 emits no machine-checkable citations; the scorecard records
        # citation coverage 0 for it. V3 adapters populate this.
        "citations": [],
        # V1 has no calibration pass. Calibration is emitted by v3+ adapters
        # as part of the rubric output (NUM-852).
        "calibration": None,
        "raw": raw,
    }


PIPELINES = {
    "v1": run_v1,
}
