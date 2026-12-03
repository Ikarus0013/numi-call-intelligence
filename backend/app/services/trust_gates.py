"""V3 L0 trust gates (NUM-844): call-type classification + scorability verdict.

L0 is the first layer of the V3 engine. It runs after transcription (and a
best-effort diarization pass) and before any judgment layer:

  1. classify the call type (discovery/demo/negotiation/internal/no_show/
     voicemail/other) with a confidence score, persisted per call;
  2. derive the call-metadata signals the scorability gate inspects from the
     transcript segments and ASR-level signals (NUM-845);
  3. emit a scorability verdict via ``check_scorability`` — a structured
     ``cannot_assess: <reason>`` instead of a hallucinated score when the
     input does not support judgment.

Downstream layers (V1 coaching today, L1+ in V3) must skip scoring entirely
when the verdict is ``cannot_assess``.

The classifier is deliberately deterministic (keyword/structure heuristics,
no LLM): L0 is a trust gate, and refusing to judge must itself be a
mechanically checkable CI property (see the V3 plan thesis). Missing signals
fail OPEN — a gate only refuses on positive evidence, never because a signal
(diarization, ASR confidence) is unavailable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.services.scorability import (
    MIN_PROSPECT_SECONDS,
    check_scorability,
)

CALL_TYPES: tuple[str, ...] = (
    "discovery",
    "demo",
    "negotiation",
    "internal",
    "no_show",
    "voicemail",
    "other",
)

# ---------------------------------------------------------------------------
# Classifier marker tables (German-first, English supported)
# ---------------------------------------------------------------------------

# Voicemail greetings / announcements. One hit is decisive: these phrases do
# not occur in live two-way conversation.
_VOICEMAIL_MARKERS: tuple[str, ...] = (
    "mailbox",
    "hinterlassen sie eine nachricht",
    "hinterlassen sie mir eine nachricht",
    "nach dem ton",
    "nach dem signalton",
    "sprachnachricht",
    "zurzeit nicht erreichbar",
    "derzeit nicht erreichbar",
    "voicemail",
    "leave a message",
    "leave me a message",
    "after the tone",
    "after the beep",
    "not available right now",
)

# Internal-call markers, weighted. Du-form address is scored separately —
# on German B2B sales calls prospects are addressed with Sie, so du-form
# is a strong colleague tell, but never sufficient on its own (du-culture
# prospects exist). Refusing an external call is the worse failure mode,
# so internal needs >= _INTERNAL_THRESHOLD of combined evidence.
_INTERNAL_MARKERS: dict[str, float] = {
    "team-sync": 1.0,
    "teamsync": 1.0,
    "stand-up": 1.0,
    "standup": 1.0,
    "jour fixe": 1.0,
    "all-hands": 1.0,
    "sprint-review": 1.0,
    "pipeline-zahlen": 1.0,
    "forecast-zahlen": 1.0,
    "pipeline review": 1.0,
    "bevor ich den kunden": 1.0,
    "bevor ich die kundin": 1.0,
    "before i call the customer": 1.0,
    "unser kunde": 0.6,
    "unserem kunden": 0.6,
    "our customer": 0.6,
    "forecast": 0.4,
    "lass uns": 0.4,
    "weekly": 0.4,
}
_INTERNAL_THRESHOLD: float = 2.0
_DE_DU_FORM = re.compile(r"\b(du|dir|dich|dein(?:e[mnrs]?)?)\b")

# Demo: actually showing the product, not merely proposing a future demo
# ("schicken Sie mir eine Demo" must stay discovery), hence the weak weight
# on the bare word.
_DEMO_MARKERS: dict[str, float] = {
    "zeige ich ihnen": 1.0,
    "zeige ihnen": 1.0,
    "ich zeige dir": 1.0,
    "bildschirm teilen": 1.0,
    "meinen bildschirm": 1.0,
    "wie sie hier sehen": 1.0,
    "share my screen": 1.0,
    "let me show you": 1.0,
    "as you can see here": 1.0,
    "welcome to the demo": 1.0,
    "willkommen zur": 0.6,
    "demo": 0.4,
}

_NEGOTIATION_MARKERS: dict[str, float] = {
    "rabatt": 1.0,
    "nachlass": 1.0,
    "skonto": 1.0,
    "listenpreis": 1.0,
    "vertragslaufzeit": 1.0,
    "kündigungsfrist": 1.0,
    "discount": 1.0,
    "contract terms": 1.0,
    "verhandl": 0.6,
    "vertrag": 0.4,
    "laufzeit": 0.4,
    "angebot": 0.4,
    "pricing": 0.4,
    "preis": 0.4,
}

_DISCOVERY_MARKERS: dict[str, float] = {
    "wie machen sie das heute": 1.0,
    "wie lösen sie das heute": 1.0,
    "das heute lösen": 1.0,
    "wie groß ist ihr": 1.0,
    "erzählen sie mir": 1.0,
    "nächste sinnvolle schritt": 1.0,
    "sinnvoller nächster schritt": 1.0,
    "how do you currently": 1.0,
    "tell me about": 1.0,
    "useful next step": 1.0,
    "passt das kurz": 0.6,
    "haben sie kurz zeit": 0.6,
    "do you have a minute": 0.6,
}


def _score(text: str, markers: dict[str, float]) -> float:
    return sum(weight for marker, weight in markers.items() if marker in text)


def classify_call_type(
    segments: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    prospect_talk_seconds: float | None = None,
) -> tuple[str, float]:
    """Classify a call into one of ``CALL_TYPES`` with a confidence in [0, 1].

    Structural verdicts (voicemail, internal, no_show) take precedence over
    content verdicts (demo, negotiation, discovery) because they are the
    ones the scorability gate keys on. ``prospect_talk_seconds`` is None
    when no speaker labels exist (diarization unavailable) — the no_show
    classification is then never made (fail open).
    """
    text = " ".join(str(seg.get("text", "")) for seg in segments).lower()

    if any(marker in text for marker in _VOICEMAIL_MARKERS):
        return "voicemail", 0.95

    internal_score = _score(text, _INTERNAL_MARKERS)
    if _DE_DU_FORM.search(text):
        internal_score += 1.0
    if internal_score >= _INTERNAL_THRESHOLD:
        return "internal", min(0.95, 0.5 + 0.15 * internal_score)

    if prospect_talk_seconds is not None and prospect_talk_seconds < MIN_PROSPECT_SECONDS:
        return "no_show", 0.9 if prospect_talk_seconds == 0 else 0.75

    question_bonus = min(text.count("?"), 4) * 0.25
    content_scores = {
        "demo": _score(text, _DEMO_MARKERS),
        "negotiation": _score(text, _NEGOTIATION_MARKERS),
        "discovery": _score(text, _DISCOVERY_MARKERS) + question_bonus,
    }
    top_type = max(content_scores, key=lambda t: content_scores[t])
    top_score = content_scores[top_type]
    if top_score <= 0:
        return "other", 0.3
    return top_type, min(0.9, 0.4 + 0.15 * top_score)


# ---------------------------------------------------------------------------
# Metadata derivation
# ---------------------------------------------------------------------------


def _seg_seconds(seg: dict[str, Any], start_key: str, end_key: str) -> tuple[float | None, float | None]:
    if "t_start_ms" in seg or "t_end_ms" in seg:
        start = seg.get("t_start_ms")
        end = seg.get("t_end_ms")
        return (
            start / 1000.0 if start is not None else None,
            end / 1000.0 if end is not None else None,
        )
    return seg.get(start_key), seg.get(end_key)


def derive_call_metadata(
    segments: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    duration_seconds: float | None = None,
    language: str | None = None,
    asr_mean_confidence: float | None = None,
) -> dict[str, Any]:
    """Derive the L0 signal dict from transcript segments + ASR-level signals.

    Segment shape is either the production transcript shape
    (``start``/``end`` seconds, NUM-845 ``asr_confidence``, post-diarization
    ``speaker``) or the eval-fixture shape (``t_start_ms``/``t_end_ms``).
    ``prospect_talk_seconds`` is None when no segment carries a speaker
    label — callers must fail open on the no-show gate in that case.
    """
    derived_end = 0.0
    prospect_talk: float | None = None
    speakers: set[str] = set()
    confidences: list[float] = []

    for seg in segments:
        start, end = _seg_seconds(seg, "start", "end")
        if end is not None:
            derived_end = max(derived_end, end)
        speaker = seg.get("speaker")
        if speaker is not None:
            if prospect_talk is None:
                prospect_talk = 0.0
            if speaker not in ("", "unknown"):
                speakers.add(speaker)
            if speaker == "prospect" and start is not None and end is not None:
                prospect_talk += max(0.0, end - start)
        if seg.get("asr_confidence") is not None:
            confidences.append(float(seg["asr_confidence"]))

    if asr_mean_confidence is None and confidences:
        asr_mean_confidence = sum(confidences) / len(confidences)

    return {
        "duration_seconds": (
            float(duration_seconds) if duration_seconds is not None else derived_end
        ),
        "language_detected": language,
        "asr_mean_confidence": asr_mean_confidence,
        "prospect_talk_seconds": prospect_talk,
        "speaker_count": len(speakers),
    }


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TrustGateResult:
    """First-class L0 pipeline output, persisted per call."""

    call_type: str
    call_type_confidence: float
    verdict: str  # "scorable" | "cannot_assess"
    reason: str | None
    metadata: dict[str, Any]
    gates_skipped: tuple[str, ...] = ()


def run_trust_gates(
    segments: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    duration_seconds: float | None = None,
    language: str | None = None,
    asr_mean_confidence: float | None = None,
) -> TrustGateResult:
    """Run the full L0 layer: classify, derive metadata, gate.

    Missing signals fail open (the corresponding gate is skipped and named
    in ``gates_skipped``); only positive evidence produces a refusal.
    """
    derived = derive_call_metadata(
        segments,
        duration_seconds=duration_seconds,
        language=language,
        asr_mean_confidence=asr_mean_confidence,
    )

    call_type, confidence = classify_call_type(
        segments, prospect_talk_seconds=derived["prospect_talk_seconds"]
    )

    gates_skipped: list[str] = []
    gate_input = dict(derived)
    gate_input["call_type"] = call_type
    gate_input["all_speakers_same_company"] = call_type == "internal"
    if gate_input["prospect_talk_seconds"] is None:
        gate_input["prospect_talk_seconds"] = MIN_PROSPECT_SECONDS
        gates_skipped.append("no_show")
    if gate_input["asr_mean_confidence"] is None:
        gate_input["asr_mean_confidence"] = 1.0
        gates_skipped.append("low_asr_confidence")
    if gate_input["language_detected"] is None:
        gate_input["language_detected"] = "de"
        gates_skipped.append("wrong_language")

    verdict, reason = check_scorability(gate_input)

    return TrustGateResult(
        call_type=call_type,
        call_type_confidence=round(confidence, 4),
        verdict=verdict,
        reason=reason,
        metadata=gate_input,
        gates_skipped=tuple(gates_skipped),
    )
