"""Modalpartikel-aware keyword counting for German sales transcripts (NUM-846).

A keyword hit is not equivalent to a buying signal when it appears in a heavily
hedged context. "Wir müssten halt mal die Budgetfreigabe klären" mentions
"Budgetfreigabe" but signals delay, not commitment. This module counts keyword
occurrences with per-occurrence hedging context, producing:

- ``raw_count``      — total occurrences regardless of context
- ``hedged_count``   — occurrences inside a hedged utterance
- ``genuine_count``  — occurrences inside a genuine commitment utterance
- ``effective_weight`` — calibrated buying-signal weight for this keyword
                         across all mentions

Design contract:
- Pure function: no I/O, no LLM, no randomness.
- Segments use the same dict schema as coaching_v2.metrics.
- Uses the hedging detector from this module; no additional external deps.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.services.german_nlp.hedging import detect_hedge

_WORD_RE = re.compile(r"[A-Za-zÄÖÜäöüß]+")


@dataclass(frozen=True)
class KeywordCountResult:
    """Modalpartikel-aware keyword count for a single keyword across segments.

    Fields
    ------
    keyword : str
        The keyword as provided.
    raw_count : int
        Total segment-level occurrences (one per segment that contains keyword).
    genuine_count : int
        Occurrences in segments classified as genuine commitment.
    hedged_count : int
        Occurrences in segments classified as hedged non-commitment.
    effective_weight : float
        Buying-signal weight (0.0–1.0):
        sum of buying_signal_weight from each matching segment, normalised
        by raw_count. 0.0 if raw_count == 0.
    """

    keyword: str
    raw_count: int
    genuine_count: int
    hedged_count: int
    effective_weight: float


def count_keyword_in_segments(
    segments: list[dict],
    keyword: str,
    speaker: str | None = "prospect",
    case_sensitive: bool = False,
) -> KeywordCountResult:
    """Count occurrences of a keyword across segments with hedging context.

    Parameters
    ----------
    segments : list[dict]
        Diarized segments; each must contain ``"text"`` and optionally
        ``"speaker"``.
    keyword : str
        The word to search for (whole-word match; umlaut-aware).
    speaker : str | None
        If set, only segments from this speaker are considered.
        Pass ``None`` to count across all speakers.
    case_sensitive : bool
        Default False (recommended for German text).

    Returns
    -------
    KeywordCountResult
    """
    kw = keyword if case_sensitive else keyword.lower()
    raw = 0
    genuine = 0
    hedged = 0
    total_weight = 0.0

    for seg in segments:
        if speaker is not None and seg.get("speaker") != speaker:
            continue
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        tokens = [
            t if case_sensitive else t.lower()
            for t in _WORD_RE.findall(text)
        ]
        if kw not in tokens:
            continue
        # Keyword found in this segment — classify hedging context
        raw += 1
        result = detect_hedge(text)
        total_weight += result.buying_signal_weight
        if result.is_hedged:
            hedged += 1
        else:
            genuine += 1

    effective = round(total_weight / raw, 4) if raw > 0 else 0.0
    return KeywordCountResult(
        keyword=keyword,
        raw_count=raw,
        genuine_count=genuine,
        hedged_count=hedged,
        effective_weight=effective,
    )


def count_keywords_in_segments(
    segments: list[dict],
    keywords: list[str],
    speaker: str | None = "prospect",
) -> dict[str, KeywordCountResult]:
    """Count multiple keywords, each with hedging context.

    Parameters
    ----------
    segments : list[dict]
        Diarized segments.
    keywords : list[str]
        Keywords to track (e.g. ["Budget", "Entscheidung", "Vertrag"]).
    speaker : str | None
        Filter by speaker label or count across all speakers.

    Returns
    -------
    dict[str, KeywordCountResult]
        Keyed by keyword (as provided).
    """
    return {
        kw: count_keyword_in_segments(segments, kw, speaker=speaker)
        for kw in keywords
    }
