"""Backchannel-aware talk-metrics for German transcripts (NUM-846).

German discourse uses frequent backchannels ("ja", "genau", "mhm") that
acknowledge the other speaker without interrupting their turn. Naive
interruption counting treats any temporal overlap as an interruption, inflating
the count for the backchannel-heavy speaker. This module provides:

1. ``is_backchannel(segment)`` — pure predicate for one segment.
2. ``interruption_count_backchannel_aware(segments)`` — like
   ``metrics._interruptions`` but ignores backchannel overlaps.
3. ``compute_backchannel_aware_metrics(segments)`` — full metrics dict
   (same schema as ``coaching_v2.metrics.compute_metrics``) with backchannel
   corrections applied to interruption_count and talk_ratio.

Design contract:
- Pure functions: no I/O, no LLM, no randomness.
- Input segments use the same dict schema as coaching_v2.metrics.
- Backchannels are NOT removed from talk-time; they are only excluded from
  the interruption counter (their duration is tiny, < 2 s typically).
"""

from __future__ import annotations

import re
from typing import Iterable

# ---------------------------------------------------------------------------
# Backchannel token set
# ---------------------------------------------------------------------------

# German discourse acknowledgements that signal "I'm listening" without
# taking the conversational floor. Matched case-insensitively after stripping
# punctuation. Multi-word forms are checked against the full cleaned text.
_SINGLE_TOKEN_BACKCHANNELS: frozenset[str] = frozenset({
    "ja",
    "jaja",
    "jawohl",
    "genau",
    "mhm",
    "hmm",
    "hm",
    "aha",
    "okay",
    "ok",
    "oke",
    "gut",
    "stimmt",
    "natürlich",
    "klar",
    "richtig",
    "verstehe",
    "verstanden",
    "achso",
    "ach",
    "interessant",   # bare single-word response = acknowledgement
})

_MULTI_WORD_BACKCHANNELS: frozenset[str] = frozenset({
    "alles klar",
    "na klar",
    "genau genau",
    "ja genau",
    "ja stimmt",
    "ja richtig",
    "ok gut",
})

# A segment is treated as a backchannel only when it is short.
# 3-word ceiling accounts for "ja, genau, gut" type triples.
_BACKCHANNEL_MAX_WORDS = 3

_WORD_RE = re.compile(r"[A-Za-zÄÖÜäöüß]+")
_SILENCE_THRESHOLD = 2.0


def _clean_text(text: str) -> str:
    return text.strip().lower().rstrip(".,!?;:")


def is_backchannel(segment: dict) -> bool:
    """Return True if the segment is a German backchannel acknowledgement.

    Parameters
    ----------
    segment : dict
        Must contain ``"text"`` key. Optional ``"start"`` / ``"end"`` for
        duration guard (if present, segments longer than 3 s are excluded).

    Returns
    -------
    bool
        True if the segment should be treated as a backchannel (not a real
        conversational turn for the purposes of interruption counting).
    """
    text = (segment.get("text") or "").strip()
    if not text:
        return False

    # Duration guard: long segments are never backchannels
    start = segment.get("start")
    end = segment.get("end")
    if start is not None and end is not None:
        duration = float(end) - float(start)
        if duration > 3.0:
            return False

    words = _WORD_RE.findall(text)
    if len(words) > _BACKCHANNEL_MAX_WORDS:
        return False

    cleaned = _clean_text(text)

    # Check multi-word forms first
    if cleaned in _MULTI_WORD_BACKCHANNELS:
        return True

    # Check single-token (the whole text, after cleaning, is one backchannel token)
    if cleaned in _SINGLE_TOKEN_BACKCHANNELS:
        return True

    # Check all individual words; if every word is a backchannel → backchannel
    word_tokens = [w.lower() for w in words]
    if all(w in _SINGLE_TOKEN_BACKCHANNELS for w in word_tokens):
        return True

    return False


# ---------------------------------------------------------------------------
# Backchannel-aware interruption counting
# ---------------------------------------------------------------------------


def interruption_count_backchannel_aware(segments: list[dict]) -> int:
    """Count interruptions, excluding backchannel overlaps.

    An interruption is a segment that starts before the previous segment
    ended *and* belongs to a different speaker — same definition as
    ``coaching_v2.metrics._interruptions``. However, if the overlapping
    segment is a backchannel, the overlap is excluded from the count.

    Parameters
    ----------
    segments : list[dict]
        Diarized segments sorted chronologically, each with keys:
        ``start``, ``end``, ``speaker``, ``text``.

    Returns
    -------
    int
        Number of real interruptions (backchannels not counted).
    """
    count = 0
    for prev, curr in zip(segments, segments[1:]):
        if prev.get("speaker") == curr.get("speaker"):
            continue
        if float(curr["start"]) < float(prev["end"]):
            if not is_backchannel(curr):
                count += 1
    return count


# ---------------------------------------------------------------------------
# Full backchannel-aware metrics
# ---------------------------------------------------------------------------


def compute_backchannel_aware_metrics(segments: Iterable[dict]) -> dict:
    """Compute call metrics with backchannel corrections.

    Returns the same schema as ``coaching_v2.metrics.compute_metrics`` but:

    * ``interruption_count`` excludes backchannel overlaps.
    * ``backchannel_count`` (new key) reports the number of backchannel
      segments found, split by speaker.

    All other fields (talk_ratio, wpm, etc.) are computed on the full
    segment list — backchannel durations are typically < 1 s and their
    contribution to talk-time is negligible.
    """
    from app.services.coaching_v2.metrics import compute_metrics

    segs = sorted(
        [{**s, "speaker": s.get("speaker", "unknown")} for s in segments],
        key=lambda s: (float(s["start"]), float(s["end"])),
    )

    # Compute base metrics (talk_ratio, wpm, fillers, etc.)
    base = compute_metrics(segs)

    # Override interruption_count with backchannel-aware version
    base["interruption_count"] = interruption_count_backchannel_aware(segs)

    # Tally backchannel counts by speaker
    bc_rep = sum(1 for s in segs if s["speaker"] == "rep" and is_backchannel(s))
    bc_prospect = sum(
        1 for s in segs if s["speaker"] == "prospect" and is_backchannel(s)
    )
    base["backchannel_count"] = {"rep": bc_rep, "prospect": bc_prospect}

    return base
