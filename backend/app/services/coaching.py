import json
import logging
import uuid

import anthropic
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.llm_client import chat  # NUM-1046: central LLM wrapper
from app.models.call import Call
from app.models.coaching_result import CoachingResult as CoachingResultModel
from app.models.transcript import Transcript
from app.schemas.coaching import CoachingResult

logger = logging.getLogger(__name__)

# `import anthropic` is retained above for the _COACHING_TOOL ToolParam annotation.
# NUM-725: bool-only signal so post-deploy debug doesn't need a curl
# round-trip through the worker just to learn if the key reached the
# container. Logs once at import. Value never logged.
logger.info(
    "coaching:anthropic_client_init claude_api_key_present=%s",
    bool(settings.claude_api_key),
)

# ~8000 tokens at ~4 chars/token — first chunk used when transcript exceeds limit
_MAX_TRANSCRIPT_CHARS = 30_000

_SYSTEM_PROMPT_COLD_CALL = """You are an expert B2B sales coach specializing in German-language cold calls. Your job is to analyze call transcripts and deliver concrete, actionable coaching feedback that helps sales reps improve.

## German B2B Cold Call Norms

- German business culture values efficiency, directness, and professionalism. Small talk is minimal.
- The rep must establish relevance within the first 30 seconds or the prospect will disengage.
- Discovery is non-negotiable: understand the prospect's situation before presenting a solution.
- Value proposition must be specific to the prospect's role and industry, never generic.
- Objections should be acknowledged with empathy before being addressed — dismissing them destroys rapport.
- Optimal call length: 3–7 minutes. Under 3 minutes usually signals poor engagement; over 8 minutes often means the rep is rambling or lost control.
- Closing: in German B2B, a clear next step (calendar invite, follow-up call, email) is the goal — not an immediate yes.

## Scoring Dimensions

### Overall Score (0–100)
Holistic assessment balancing all dimensions below.
- 80–100: Strong call, rep handled it professionally and made meaningful progress
- 60–79: Competent with 1–2 clear improvement areas
- 40–59: Below average, multiple issues undermine effectiveness
- 0–39: Poor execution, call unlikely to produce pipeline

### Discovery Score (0–100)
Did the rep ask qualifying questions and listen to the answers?
- 80+: 3+ open-ended questions, actively listened, adapted pitch based on answers
- 60–79: Some questions but insufficient depth or follow-through
- Below 60: Went straight to pitch with no meaningful discovery

### Objection Handling Score (0–100)
How did the rep respond to pushback or hesitation?
- 80+: Acknowledged the objection, validated the concern, reframed with relevant value, stayed composed
- 60–79: Handled some objections but missed opportunities or became slightly defensive
- Below 60: Ignored objections, became pushy, or capitulated without a response

## Issue Tags
Assign any that apply:
- `too_fast`: Rep spoke too quickly for comfortable comprehension
- `no_discovery`: Rep skipped qualifying questions entirely
- `no_value_prop`: Rep failed to articulate a clear, specific value proposition
- `objection_missed`: Rep failed to address one or more prospect objections
- `too_long`: Call exceeded useful length with diminishing returns
- `good_call`: Call was executed well overall (can co-exist with minor issue tags)

## Feedback Standards

Be concrete, not generic. Reference specific moments and language from the transcript. Do not write praise or criticism that could apply to any call — every strength and improvement must point to a specific behavior. Use professional coaching language appropriate for B2B sales training."""

_SYSTEM_PROMPT_DISCOVERY = """You are an expert B2B sales coach specializing in German-language discovery and demo calls. Your job is to analyze call transcripts and deliver concrete, actionable coaching feedback that helps sales reps improve consultative selling skills.

## German B2B Discovery & Demo Call Norms

- The prospect has already agreed to meet — the goal now shifts from gaining attention to earning trust and identifying real fit.
- Open with a clear agenda and confirm time available. Do not start pitching before confirming the prospect's current situation.
- Discovery depth matters more than pitch polish: understand budget, timeline, decision process, and existing alternatives before presenting anything.
- Active listening signals (paraphrasing, follow-up questions) build trust and reveal hidden requirements.
- Demo calls should be tailored to the specific pain points uncovered in discovery — generic demos lose deals.
- Stakeholder mapping: identify who else is involved in the decision before the call ends.
- Every discovery or demo call must close with a defined next step agreed to by the prospect (not just promised by the rep).
- Optimal call length: 30–60 minutes. Short calls usually mean insufficient depth; very long calls often signal lack of structure.

## Scoring Dimensions

### Overall Score (0–100)
Holistic assessment balancing all dimensions below.
- 80–100: Strong structured call with clear discovery, tailored content, and committed next step
- 60–79: Competent with 1–2 improvement areas (e.g. shallow discovery or weak close)
- 40–59: Below average — pitch-heavy with limited discovery or no agreed next step
- 0–39: Poor execution, unlikely to advance the deal

### Discovery Score (0–100)
Did the rep uncover the prospect's situation, pain, impact, and decision process?
- 80+: Probed across SPIN dimensions (situation, problem, implication, need-payoff), listened actively, and adapted demo or pitch based on answers
- 60–79: Some discovery but surface-level; missed key qualifying dimensions (budget, timeline, or decision makers)
- Below 60: Jumped to pitch with little or no qualifying; prospect's needs remain unclear

### Objection Handling Score (0–100)
How did the rep respond to concern, hesitation, or comparison questions?
- 80+: Acknowledged the concern, explored it further before responding, addressed root cause with relevant evidence
- 60–79: Handled objections but responses were generic or not anchored to the prospect's stated needs
- Below 60: Deflected, over-argued, or capitulated without exploring the underlying concern

## Issue Tags
Assign any that apply:
- `too_fast`: Rep spoke too quickly, rushed through demo, or skipped agenda-setting
- `no_discovery`: Rep moved to pitch/demo without establishing needs, budget, or buying process
- `no_value_prop`: Rep failed to connect product capabilities to the specific pain points uncovered
- `objection_missed`: Rep ignored or superficially dismissed a concern raised by the prospect
- `too_long`: Call ran significantly over useful length, losing prospect engagement
- `good_call`: Call was executed well overall (can co-exist with minor issue tags)

## Feedback Standards

Be concrete, not generic. Reference specific moments, questions asked (or not asked), and language from the transcript. Distinguish between cold-call skills (opening hook, brevity) and consultative skills (discovery depth, tailoring, structured close). Use professional coaching language appropriate for B2B sales training."""

_CALL_TYPE_LABELS = {
    "cold_call": "outbound cold call",
    "discovery": "discovery call",
    "demo": "product demo call",
    "follow_up": "follow-up call",
    "closing": "closing call",
    "other": "sales call",
}


def _get_system_prompt(call_type: str | None) -> str:
    if call_type in ("discovery", "demo", "follow_up", "closing"):
        return _SYSTEM_PROMPT_DISCOVERY
    return _SYSTEM_PROMPT_COLD_CALL

_COACHING_TOOL: anthropic.types.ToolParam = {
    "name": "submit_coaching_analysis",
    "description": "Submit the structured coaching analysis for the sales call transcript.",
    "input_schema": {
        "type": "object",
        "properties": {
            "overall_score": {
                "type": "integer",
                "minimum": 0,
                "maximum": 100,
                "description": "Overall call quality score (0–100)",
            },
            "summary": {
                "type": "string",
                "description": "1–2 sentences describing what happened on this call",
            },
            "strengths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "2–3 concrete things the rep did well, referencing specific moments",
            },
            "improvements": {
                "type": "array",
                "items": {"type": "string"},
                "description": "2–3 specific, actionable improvements the rep should make",
            },
            "objection_handling_score": {
                "type": "integer",
                "minimum": 0,
                "maximum": 100,
                "description": "How well the rep handled objections (0–100)",
            },
            "discovery_score": {
                "type": "integer",
                "minimum": 0,
                "maximum": 100,
                "description": "How well the rep ran discovery and asked qualifying questions (0–100)",
            },
            "issue_tags": {
                "type": "array",
                "items": {
                    "type": "string",
                    "enum": [
                        "too_fast",
                        "no_discovery",
                        "no_value_prop",
                        "objection_missed",
                        "too_long",
                        "good_call",
                    ],
                },
                "description": "Tags identifying specific issues or quality signals on the call",
            },
        },
        "required": [
            "overall_score",
            "summary",
            "strengths",
            "improvements",
            "objection_handling_score",
            "discovery_score",
            "issue_tags",
        ],
    },
}


async def analyze_call(call_id: uuid.UUID, db: Session) -> CoachingResult | None:
    """Fetch a completed transcript, run Claude coaching analysis, and persist the result."""
    call = db.query(Call).filter(Call.id == call_id).first()
    if call is None:
        raise ValueError(f"Call {call_id} not found")

    # NUM-844: V3 L0 trust gate. An unscorable call must never receive a
    # score — the dispatcher already skips refusals, this guard makes the
    # invariant hold for every caller (retries, manual re-runs).
    if call.scorability_verdict == "cannot_assess":
        logger.info(
            "analyze_call: call %s is unscorable (%s); skipping coaching",
            call_id, call.scorability_reason,
        )
        if call.status != "done":
            call.status = "done"
            db.commit()
        return None

    transcript_row = db.query(Transcript).filter(Transcript.call_id == call_id).first()
    if transcript_row is None:
        raise ValueError(f"No transcript found for call {call_id}")

    try:
        call.status = "analyzing"
        db.commit()

        transcript = transcript_row.full_text[:_MAX_TRANSCRIPT_CHARS]
        system_prompt = _get_system_prompt(call.call_type)
        type_label = _CALL_TYPE_LABELS.get(call.call_type or "other", "sales call")

        response = await chat(
            model=settings.llm_model_scoring,
            max_tokens=1024,
            system=[
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            tools=[_COACHING_TOOL],
            tool_choice={"type": "tool", "name": "submit_coaching_analysis"},
            messages=[
                {
                    "role": "user",
                    "content": (
                        f"Analyze this German B2B {type_label} transcript and provide coaching feedback:\n\n"
                        + transcript
                    ),
                }
            ],
        )

        tool_block = next(
            (block for block in response.content if block.type == "tool_use"),
            None,
        )
        if tool_block is None:
            raise ValueError("Claude returned no tool_use block")

        result = CoachingResult(**tool_block.input)

        coaching_row = CoachingResultModel(
            id=uuid.uuid4(),
            workspace_id=call.workspace_id,
            call_id=call_id,
            overall_score=result.overall_score,
            summary=result.summary,
            strengths=result.strengths,
            improvements=result.improvements,
            objection_handling_score=result.objection_handling_score,
            discovery_score=result.discovery_score,
            issue_tags=result.issue_tags,
            raw_claude_response=json.dumps(tool_block.input),
        )
        db.add(coaching_row)
        call.status = "done"

        # NUM-670: bump the workspace quota counter exactly once per call,
        # guarded inside record_processed_call by calls.processed_at IS NULL
        # so coaching retries don't double-count.
        from app.services.quota import record_processed_call

        first_processing = record_processed_call(db, call.workspace_id, call.id)

        db.commit()

        # NUM-693: emit `call_processed` and re-check the activation gate
        # on the first successful processing for this call. Skipped on
        # retries (record_processed_call is idempotent and returns False
        # the second time round).
        if first_processing:
            from app.models.workspace import Workspace
            from app.services import activation, analytics

            ws = db.get(Workspace, call.workspace_id)
            if ws is not None:
                try:
                    analytics.capture(
                        "call_processed",
                        workspace_id=str(call.workspace_id),
                        rep_id=str(call.rep_id) if call.rep_id else str(call.workspace_id),
                        plan=ws.plan,
                        consent_attested=bool(ws.consent_attested),
                        call_id=str(call.id),
                        calls_processed=ws.calls_processed,
                    )
                except Exception:
                    logger.exception(
                        "Failed to emit 'call_processed' for call %s", call.id
                    )

                if call.rep_id is not None:
                    activation.check_and_fire_activated(
                        db, call.workspace_id, call.rep_id
                    )
                    db.commit()

        return result

    except Exception as exc:
        logger.exception("Coaching analysis failed for call %s", call_id)
        call.status = "error"
        db.commit()

        # NUM-711: fire `call_processing_failed` with stage=coaching so
        # the funnel can split failure reasons between transcription
        # and coaching stages. Mirrors the transcription-stage emit in
        # services/transcription so both paths leave a paper trail.
        from app.models.workspace import Workspace
        from app.services import analytics

        ws = db.get(Workspace, call.workspace_id)
        if ws is not None:
            try:
                analytics.capture(
                    "call_processing_failed",
                    workspace_id=str(call.workspace_id),
                    rep_id=str(call.rep_id) if call.rep_id else str(call.workspace_id),
                    plan=ws.plan,
                    consent_attested=bool(ws.consent_attested),
                    call_id=str(call_id),
                    stage="coaching",
                    reason=type(exc).__name__,
                )
            except Exception:
                logger.exception(
                    "Failed to emit 'call_processing_failed' for call %s", call_id
                )

        raise
