"""
Real-time coaching hint generator for live calls.

Calls Claude Haiku with a short rolling transcript and returns a single
actionable hint in German. Callers are responsible for throttling
(see MIN_NEW_WORDS / MIN_HINT_INTERVAL in the WebSocket handler).
"""

import logging

from app.core.config import settings
from app.core.llm_client import chat  # NUM-1046: central LLM wrapper

logger = logging.getLogger(__name__)

# Throttle constants exported so the WebSocket handler can use them.
MIN_NEW_WORDS = 40       # minimum new words before generating another hint
MIN_HINT_INTERVAL = 15   # minimum seconds between hints

# -- System prompts (German coaching, call-type specific) --

_SYSTEM_COLD_CALL = """\
Du bist ein Echtzeit-Sales-Coach für deutschsprachige Kaltakquise-Gespräche.
Du analysierst einen laufenden Gesprächsauszug und gibst dem Rep genau \
einen kurzen, sofort umsetzbaren Hinweis — maximal 2 Sätze auf Deutsch.

Schwerpunkte Cold Call:
• Discovery-Fragen stellen bevor du pitchst
• Value Proposition klar und prospect-spezifisch formulieren
• Einwände empathisch aufnehmen, nicht übergehen
• Gesprächsziel: konkretes Next Step vereinbaren

Sei spezifisch, verweise auf das Gespräch — kein generisches Feedback."""

_SYSTEM_DISCOVERY = """\
Du bist ein Echtzeit-Sales-Coach für deutschsprachige Discovery Calls.
Du analysierst einen laufenden Gesprächsauszug und gibst dem Rep genau \
einen kurzen, sofort umsetzbaren Hinweis — maximal 2 Sätze auf Deutsch.

Schwerpunkte Discovery:
• BANT vollständig abdecken (Budget, Authority, Need, Timing)
• Aktiv zuhören: paraphrasieren, nachfragen
• Stakeholder-Map: wer entscheidet sonst noch?
• Ziel: Next Step vom Prospect bestätigt bekommen

Sei spezifisch, verweise auf das Gespräch — kein generisches Feedback."""

_SYSTEM_DEMO = """\
Du bist ein Echtzeit-Sales-Coach für deutschsprachige Demo Calls.
Du analysierst einen laufenden Gesprächsauszug und gibst dem Rep genau \
einen kurzen, sofort umsetzbaren Hinweis — maximal 2 Sätze auf Deutsch.

Schwerpunkte Demo:
• Demo auf Pain Points des Prospects zuschneiden
• Buying-Signale (Preisfragen, Timelines, Team-Rollout) aufgreifen
• Einwände mit Neugier, nicht Defensivität behandeln
• Ziel: Next Step (Proposal, Trial, Folgegespräch) vereinbaren

Sei spezifisch, verweise auf das Gespräch — kein generisches Feedback."""

_HINT_TOOL: dict = {
    "name": "submit_hint",
    "description": "Reiche einen konkreten Echtzeit-Coaching-Hinweis ein.",
    "input_schema": {
        "type": "object",
        "properties": {
            "hint": {
                "type": "string",
                "description": "Der Hinweis auf Deutsch, maximal 2 Sätze, sofort umsetzbar.",
            },
            "type": {
                "type": "string",
                "enum": ["discovery", "objection", "positive"],
                "description": (
                    "discovery = fehlende Qualifizierung/BANT-Lücke; "
                    "objection = unbehandelter Einwand; "
                    "positive = Stärke bestätigen"
                ),
            },
        },
        "required": ["hint", "type"],
    },
}


def _system_for(call_type: str) -> str:
    if call_type == "demo":
        return _SYSTEM_DEMO
    if call_type in ("discovery", "follow_up", "closing"):
        return _SYSTEM_DISCOVERY
    return _SYSTEM_COLD_CALL


async def generate_hint(rolling_transcript: str, call_type: str) -> dict | None:
    """
    Generate a live coaching hint from the rolling transcript.

    Returns {"hint": str, "type": str} or None on failure / empty transcript.
    Uses Haiku for speed (~400–700 ms p50 latency).
    """
    if not rolling_transcript.strip():
        return None

    # Feed the last ~750 words to keep latency low
    excerpt = rolling_transcript[-3_500:]

    try:
        response = await chat(
            model=settings.llm_model_live_hints,
            max_tokens=120,
            system=_system_for(call_type),
            tools=[_HINT_TOOL],
            tool_choice={"type": "tool", "name": "submit_hint"},
            messages=[
                {
                    "role": "user",
                    "content": (
                        "Analysiere diesen laufenden Gesprächsauszug und gib "
                        "genau einen Coaching-Hinweis:\n\n" + excerpt
                    ),
                }
            ],
        )
        tool_block = next(
            (b for b in response.content if b.type == "tool_use"), None
        )
        if tool_block is None:
            return None
        return {"hint": tool_block.input["hint"], "type": tool_block.input["type"]}

    except Exception:
        logger.exception("Hint generation failed")
        return None
