import logging
import uuid

from app.core.config import settings
from app.core.llm_client import chat  # NUM-1046: central LLM wrapper
from app.schemas.coaching import CoachingResult
from app.services.coaching import _COACHING_TOOL, _SYSTEM_PROMPT_COLD_CALL

logger = logging.getLogger(__name__)


def _build_prospect_system_prompt(persona: dict) -> str:
    industry = persona.get("industry", "Technologie")
    role = persona.get("role", "Entscheidungsträger")
    company_size = persona.get("company_size", "mittelständisch")
    pain_points = persona.get("pain_points") or "allgemeine operative Herausforderungen"
    difficulty = persona.get("difficulty", "medium")

    return f"""Du bist {role} bei einem {company_size} Unternehmen in der {industry}-Branche.
Deine aktuellen Herausforderungen: {pain_points}
Schwierigkeitsgrad: {difficulty}

Verhalte dich wie ein realistischer Entscheidungsträger, der einen unerwarteten Cold Call erhält.
- Bei "easy": Du bist offen und neugierig, stellst Rückfragen, gibst schnell zu, wenn etwas relevant klingt
- Bei "medium": Du bist skeptisch aber höflich, willst konkrete Zahlen, hast wenig Zeit
- Bei "hard": Du bist abweisend, hast bereits 3 ähnliche Anbieter, willst sofort aufhängen, gibst nur nach wenn der Rep sehr präzise auf deinen spezifischen Pain eingeht

Antworte immer auf Deutsch. Halte deine Antworten kurz (1-4 Sätze). Bleibe immer in der Rolle.
Beginne das Gespräch mit: "Ja, hallo?" wenn du die erste Nachricht erhältst."""


async def get_prospect_reply(persona: dict, messages: list[dict]) -> str:
    system_prompt = _build_prospect_system_prompt(persona)
    claude_messages = [
        {
            "role": "user" if m["role"] == "rep" else "assistant",
            "content": m["content"],
        }
        for m in messages
    ]

    response = await chat(
        model=settings.llm_model_scoring,
        max_tokens=256,
        system=system_prompt,
        messages=claude_messages,
    )
    return response.content[0].text


async def evaluate_practice_session(persona: dict, messages: list[dict]) -> dict:
    transcript = "\n".join(
        f"{'Rep' if m['role'] == 'rep' else 'Prospect'}: {m['content']}"
        for m in messages
    )

    response = await chat(
        model=settings.llm_model_scoring,
        max_tokens=1024,
        system=[
            {
                "type": "text",
                "text": _SYSTEM_PROMPT_COLD_CALL,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        tools=[_COACHING_TOOL],
        tool_choice={"type": "tool", "name": "submit_coaching_analysis"},
        messages=[
            {
                "role": "user",
                "content": (
                    "Analyze this German B2B cold call (practice session) transcript and provide coaching feedback:\n\n"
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
    return result.model_dump()


def create_session_from_training_call(
    workspace_id: uuid.UUID, call_id: uuid.UUID, rep_id: uuid.UUID, db
) -> uuid.UUID:
    from app.models.call import Call
    from app.models.coaching_result import CoachingResult as CoachingResultModel
    from app.models.practice_session import PracticeSession

    call = (
        db.query(Call)
        .filter(
            Call.workspace_id == workspace_id,
            Call.id == call_id,
            Call.is_training_call == True,  # noqa: E712
        )
        .first()
    )
    if call is None:
        raise ValueError(f"Training call {call_id} not found")

    coaching = (
        db.query(CoachingResultModel)
        .filter(
            CoachingResultModel.workspace_id == workspace_id,
            CoachingResultModel.call_id == call_id,
        )
        .first()
    )

    persona: dict = {
        "industry": "Technologie",
        "role": "Entscheidungsträger",
        "company_size": "mittelständisch",
        "pain_points": "allgemeine operative Herausforderungen",
        "difficulty": "medium",
    }

    if coaching:
        issue_tags = coaching.issue_tags or []
        if "no_discovery" in issue_tags or "objection_missed" in issue_tags:
            persona["difficulty"] = "hard"
        elif "good_call" in issue_tags:
            persona["difficulty"] = "easy"

        if call.prospect_type:
            persona["role"] = call.prospect_type

        if coaching.summary:
            persona["pain_points"] = coaching.summary[:200]

    session_id = uuid.uuid4()
    session = PracticeSession(
        id=session_id,
        workspace_id=workspace_id,
        rep_id=rep_id,
        persona=persona,
        messages=[],
        status="active",
    )
    db.add(session)
    db.commit()
    return session_id
