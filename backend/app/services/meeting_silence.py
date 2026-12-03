"""Whisper silence-hallucination guard for the meeting pipeline (NUM-1157).

LIVE INCIDENT (2026-07-15): a real prospect call was captured + "processed"
but the transcript was only the string "Thank you." — the textbook Whisper
silence hallucination. On silent / near-silent / wrong-source audio, large-v3
does not return an empty transcript; it emits a small set of phantom phrases
("Thank you.", "Thank you for watching.", "Thanks for watching.", etc.). Those
non-empty phantoms sailed straight past the only existing empty-transcript
check and got summarised as if they were a real meeting — a fabricated summary
presented as fact.

This module is the guard: given the raw Whisper segments (and, when known, the
audio duration) it decides whether the transcript is real speech or a silence
artefact, so `process_meeting` can short-circuit to an honest
"no speech detected" state instead of paying for diarization + an LLM summary
of nothing.

Deliberately dependency-free and pure so it is unit-testable without a model,
a box, or a DB (see tests/test_meeting_silence.py).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Known Whisper silence/no-speech hallucinations. Normalised (lowercased,
# punctuation-stripped, whitespace-collapsed) before comparison, so
# "Thank you." / "Thank you!" / "  thank  you  " all collapse to "thank you".
# Sourced from the observed incident plus the widely-documented large-v3 /
# large-v2 phantom set (training data is dominated by YouTube outros, hence the
# "thanks for watching" / "please subscribe" family). Includes the German and
# Dutch equivalents because the meeting pipeline auto-detects language and our
# ICP is DACH/NL.
_HALLUCINATION_PHRASES: frozenset[str] = frozenset(
    {
        # English (the incident + YouTube-outro family)
        "thank you",
        "thank you very much",
        "thank you so much",
        "thank you for watching",
        "thanks for watching",
        "thank you for watching this video",
        "please subscribe",
        "please subscribe to my channel",
        "like and subscribe",
        "see you next time",
        "see you in the next video",
        "bye",
        "bye bye",
        "you",
        "the end",
        # German
        "danke",
        "danke schon",
        "vielen dank",
        "vielen dank furs zuschauen",
        "untertitelung des zdf fur funk",
        "untertitel der amara org community",
        "untertitel im auftrag des zdf",
        # Dutch
        "dank je",
        "dank je wel",
        "bedankt voor het kijken",
        "ondertiteld door de amara org gemeenschap",
        # NUM-1184: the DE/NL silence-loop filler observed on bya-gavt-oig
        # (2026-07-23) — non-speech stretches transcribe as a wall of "Ja."
        # segments. Whole-transcript "ja" is never a real meeting (gate), and
        # in-meeting runs of it are collapsed by `scrub_artifact_segments`.
        "ja",
        "nee",
    }
)

# Below this many spoken words per minute we treat the transcript as
# effectively silent even if the phrases are not in the known set — a genuine
# meeting is far denser than this. Only applied when we have a trustworthy
# duration, and only above a minimum duration so a legitimately short clip
# ("okay, ship it. bye.") is not falsely flagged.
_MIN_WORDS_PER_MINUTE = 4.0
_DENSITY_MIN_DURATION_S = 45.0

_WORD_RE = re.compile(r"[^\w\s]", flags=re.UNICODE)


def _normalise(text: str) -> str:
    """Lowercase, drop punctuation, collapse whitespace. Accent-insensitive
    enough for our phrase set (we strip combining marks by comparing ASCII-
    folded forms in the phrase list, e.g. "schon" not "schön")."""
    text = text.lower().strip()
    # Fold common German/Dutch accented vowels so "schön" -> "schon" etc.,
    # matching how the phrase set is written.
    for accented, plain in (
        ("ä", "a"), ("ö", "o"), ("ü", "u"), ("ß", "ss"),
        ("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u"),
    ):
        text = text.replace(accented, plain)
    text = _WORD_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _collapse_repeats(words: list[str]) -> str:
    """Collapse an immediately-repeated phrase to a single instance so
    "thank you thank you thank you" is recognised as the "thank you" phantom.

    Whisper loops the same hallucination across a silent stretch, so a 3-minute
    silence becomes N copies of "Thank you." Rather than diff every period, we
    reduce the full word list to its shortest repeating unit when the whole
    thing is one phrase repeated back to back.
    """
    n = len(words)
    if n == 0:
        return ""
    # Try each candidate unit length that divides n; return the smallest unit
    # whose repetition reconstructs the whole list.
    for unit in range(1, n // 2 + 1):
        if n % unit != 0:
            continue
        chunk = words[:unit]
        if all(words[i : i + unit] == chunk for i in range(0, n, unit)):
            return " ".join(chunk)
    return " ".join(words)


@dataclass(frozen=True)
class SilenceVerdict:
    """Outcome of the guard. `is_silent=False` means real speech; process
    normally. `is_silent=True` carries a machine `reason` (for logs/analytics)
    and the honest, user-facing `message` shown on the meeting."""

    is_silent: bool
    reason: str = ""
    message: str = ""


# The single honest message shown to the user on a silent capture. Same wording
# the ticket asks for so the acceptance criterion is literal.
NO_SPEECH_MESSAGE = (
    "No speech detected. Check your audio source and record again. "
    "The browser tab-recorder only captures a Chrome/Edge tab with "
    '"Share tab audio" ticked, not a desktop Zoom/Teams app. '
    "For desktop-app calls, invite the Numi meeting bot instead."
)


def detect_no_speech(
    segments: list[dict], duration_seconds: float | None = None
) -> SilenceVerdict:
    """Decide whether a Whisper transcript is a silence artefact.

    Three tiers, cheapest first:
      1. Empty — no segments, or every segment text is blank.
      2. Known hallucination — the whole transcript (after collapsing Whisper's
         back-to-back repeats) is one of the documented no-speech phantoms.
      3. Too sparse — real words per minute below `_MIN_WORDS_PER_MINUTE` over a
         non-trivial duration (only when a trustworthy duration is known).

    Returns a `SilenceVerdict`; `is_silent=False` for anything that reads as a
    real meeting.
    """
    texts = [
        (seg.get("text") or "").strip()
        for seg in segments
        if (seg.get("text") or "").strip()
    ]

    # Tier 1: nothing at all.
    if not texts:
        return SilenceVerdict(True, "empty", NO_SPEECH_MESSAGE)

    joined = _normalise(" ".join(texts))
    if not joined:
        return SilenceVerdict(True, "empty", NO_SPEECH_MESSAGE)

    words = joined.split()

    # Tier 2: known phantom (after collapsing repeated loops).
    collapsed = _collapse_repeats(words)
    if collapsed in _HALLUCINATION_PHRASES:
        return SilenceVerdict(True, "hallucination", NO_SPEECH_MESSAGE)
    # ...or the whole string is itself a single phantom.
    if joined in _HALLUCINATION_PHRASES:
        return SilenceVerdict(True, "hallucination", NO_SPEECH_MESSAGE)
    # ...or the transcript is *nothing but* phantoms strung together — Whisper
    # mixes them over a long silence ("Thank you. Bye.", "Thank you. Thank you
    # for watching."). Split on sentence punctuation (which _normalise strips,
    # so use the raw joined text) and require every non-trivial piece to be a
    # known phantom. A real meeting virtually never decomposes to all-phantom,
    # so the false-positive risk is negligible.
    pieces = [
        _normalise(p) for p in re.split(r"[.!?]+", " ".join(texts)) if p.strip()
    ]
    if len(pieces) >= 2 and all(
        _collapse_repeats(p.split()) in _HALLUCINATION_PHRASES for p in pieces if p
    ):
        return SilenceVerdict(True, "hallucination", NO_SPEECH_MESSAGE)

    # Tier 3: density. Only with a trustworthy, non-trivial duration — a short
    # clip is allowed to be sparse, and a missing/zero duration must never
    # false-positive a real meeting into "no speech".
    if duration_seconds and duration_seconds >= _DENSITY_MIN_DURATION_S:
        wpm = len(words) / (duration_seconds / 60.0)
        if wpm < _MIN_WORDS_PER_MINUTE:
            return SilenceVerdict(True, "sparse", NO_SPEECH_MESSAGE)

    return SilenceVerdict(False)


# --- NUM-1184: per-segment artifact scrubbing --------------------------------
#
# The meeting-level gate above only fires when the WHOLE transcript is a
# silence artefact. On the NUM-1158 acceptance meeting (bya-gavt-oig,
# 2026-07-23) the artefacts were interleaved with real speech instead:
# non-speech stretches (music, gaps) transcribed as long runs of `***`
# (subtitle censor/music markers from Whisper's training data) and repeated
# "Ja." segments (the DE/NL silence-loop hallucination). The gate correctly
# does not fire — real speech is present — so these runs need scrubbing
# per segment before the transcript is stored and fed to the summary LLM.

# How many identical consecutive segments count as a Whisper loop. Known
# phantoms loop from the second copy; arbitrary text needs a longer run so a
# genuine emphatic repeat ("No. No.") is left alone.
_REPEAT_RUN_MIN = 3
_PHANTOM_RUN_MIN = 2


def scrub_artifact_segments(
    segments: list[dict],
) -> tuple[list[dict], int]:
    """Drop/collapse per-segment Whisper non-speech artefacts.

    Two passes:
      1. Drop segments with no lexical content — `***`-only, star-runs, pure
         punctuation, music glyphs (anything that normalises to "").
      2. Collapse runs of consecutive segments with identical normalised text
         to their FIRST segment: runs of >= `_PHANTOM_RUN_MIN` when the text is
         a known phantom (EN/DE/NL sets above), >= `_REPEAT_RUN_MIN` otherwise.

    Invariant: scrubbing never deletes text that appears only once, so an
    isolated legitimate "Ja." answer (or a genuine closing "Bye.") always
    survives; only loops are collapsed. Pass 1 runs first so a run interleaved
    with star segments ("Ja.", "***", "Ja.", ...) still collapses.

    Returns `(kept_segments, dropped_count)`. Pure and dependency-free, like
    the gate, so it is unit-testable without a model or DB.
    """
    # Pass 1: keep only segments with lexical content.
    lexical: list[tuple[dict, str]] = []
    dropped = 0
    for seg in segments:
        norm = _normalise(seg.get("text") or "")
        if not norm:
            dropped += 1
            continue
        lexical.append((seg, norm))

    # Pass 2: collapse identical-text runs.
    kept: list[dict] = []
    i = 0
    while i < len(lexical):
        seg, norm = lexical[i]
        j = i
        while j < len(lexical) and lexical[j][1] == norm:
            j += 1
        run = j - i
        threshold = (
            _PHANTOM_RUN_MIN
            if norm in _HALLUCINATION_PHRASES
            else _REPEAT_RUN_MIN
        )
        if run >= threshold:
            kept.append(seg)
            dropped += run - 1
        else:
            kept.extend(s for s, _ in lexical[i:j])
        i = j
    return kept, dropped
