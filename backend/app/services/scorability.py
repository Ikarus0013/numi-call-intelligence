"""V3 L0 trust gate: scorability verdict (NUM-845).

The L0 gate is the first filter in the V3 engine. It inspects call-level
metadata and returns a verdict *before* any rubric evaluation runs:

  ("scorable", None)                   -- proceed to L1+
  ("cannot_assess", <reason_token>)    -- refuse; no rubric is evaluated

Gate priority (first match wins):
  1. voicemail       -- call_type == "voicemail"
  2. internal_call   -- all_speakers_same_company is True
  3. call_too_short  -- duration_seconds < MIN_CALL_SECONDS
  4. no_show         -- prospect_talk_seconds < MIN_PROSPECT_SECONDS
  5. low_asr_confidence -- asr_mean_confidence < ASR_CONFIDENCE_FLOOR
  6. wrong_language  -- language_detected not in SUPPORTED_LANGUAGES

These constants are the canonical source of truth; the eval-fixture file
(tests/fixtures/v3_refusal_suite/cases.py) pins the same values so that
fixture-driven tests are self-consistent.
"""

from __future__ import annotations

MIN_CALL_SECONDS: float = 60.0
MIN_PROSPECT_SECONDS: float = 20.0
ASR_CONFIDENCE_FLOOR: float = 0.45
SUPPORTED_LANGUAGES: frozenset[str] = frozenset({"de", "en"})


def check_scorability(call_metadata: dict) -> tuple[str, str | None]:
    """Run the L0 trust gate against a call-metadata dict.

    ``call_metadata`` must contain:
      call_type                  str   -- "voicemail", "discovery", "demo", etc.
      duration_seconds           float -- total call duration
      language_detected          str   -- ISO 639-1 code, e.g. "de", "en", "fr"
      asr_mean_confidence        float -- mean(exp(avg_logprob)) across segments
      prospect_talk_seconds      float -- seconds of prospect speech
      all_speakers_same_company  bool  -- True when the call is internal

    Returns a (verdict, reason) tuple. verdict is "scorable" or
    "cannot_assess"; reason is the token string for cannot_assess cases
    (None for scorable).
    """
    call_type: str = call_metadata.get("call_type", "")
    duration: float = float(call_metadata.get("duration_seconds", 0.0))
    prospect_talk: float = float(call_metadata.get("prospect_talk_seconds", 0.0))
    same_company: bool = bool(call_metadata.get("all_speakers_same_company", False))
    asr_mean: float = float(call_metadata.get("asr_mean_confidence", 1.0))
    language: str = call_metadata.get("language_detected", "de")

    if call_type == "voicemail":
        return "cannot_assess", "voicemail"
    if same_company:
        return "cannot_assess", "internal_call"
    if duration < MIN_CALL_SECONDS:
        return "cannot_assess", "call_too_short"
    if prospect_talk < MIN_PROSPECT_SECONDS:
        return "cannot_assess", "no_show"
    if asr_mean < ASR_CONFIDENCE_FLOOR:
        return "cannot_assess", "low_asr_confidence"
    if language not in SUPPORTED_LANGUAGES:
        return "cannot_assess", "wrong_language"

    return "scorable", None
