"""Deterministic call metrics from diarized Whisper segments (NUM-337).

Pure functions only — no I/O, no LLM, no randomness. Same input always
yields the same output. The metrics layer runs before any LLM step so the
downstream coaching pipeline can reference these numbers as ground truth.

Input shape (a list of segment dicts, in chronological order):

    {
        "start": float,     # seconds
        "end": float,       # seconds
        "text": str,
        "speaker": "rep" | "prospect" | "unknown",
    }

Output is a JSON-serializable dict matching the schema documented in
`compute_metrics`.
"""

from __future__ import annotations

import re
from typing import Iterable, Literal

Speaker = Literal["rep", "prospect", "unknown"]

# German filler word list (NUM-337). Matched case-insensitively as whole
# tokens so e.g. "genauso" is not counted as "genau".
GERMAN_FILLER_WORDS: tuple[str, ...] = (
    "ähm",
    "eigentlich",
    "sozusagen",
    "quasi",
    "irgendwie",
    "genau",
)

# Gap > this threshold counts as silence (NUM-337 spec: > 2s).
_SILENCE_THRESHOLD_SECONDS = 2.0

# Token splitter: counts word-like German tokens (incl. umlauts).
_WORD_RE = re.compile(r"[A-Za-zÄÖÜäöüß']+")

# Question detection: a trailing '?' is the canonical signal. Some Whisper
# outputs omit punctuation, so we also flag interrogative sentence starters.
_QUESTION_STARTERS = {
    "wer", "wie", "was", "wann", "wo", "warum", "wieso", "weshalb",
    "welche", "welcher", "welches", "welchen", "welchem",
}

# L2 backchannel rules (NUM-849): short acknowledgment tokens that do not
# hold the floor. A segment qualifies as a backchannel when its duration is
# at most this threshold AND every token is a known backchannel token.
# Backchannels are transparent for patience and do not count as turns.
_BACKCHANNEL_MAX_SECONDS = 1.5
_BACKCHANNEL_TOKENS: frozenset[str] = frozenset({
    "mhm", "hmm", "mm",
    "ja", "okay", "ok",
    "aha", "achso", "ah", "oh",
    "richtig", "genau", "verstehe",
    "alright",
})


def _tokenize(text: str) -> list[str]:
    return _WORD_RE.findall(text)


def _is_backchannel(seg: dict) -> bool:
    """True when the segment is a short acknowledgment that holds no floor."""
    if _segment_duration(seg) > _BACKCHANNEL_MAX_SECONDS:
        return False
    tokens = [t.lower() for t in _tokenize(seg.get("text", "") or "")]
    return bool(tokens) and all(t in _BACKCHANNEL_TOKENS for t in tokens)


def _is_question(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    if stripped.endswith("?"):
        return True
    first = _tokenize(stripped)[:1]
    return bool(first) and first[0].lower() in _QUESTION_STARTERS


def _count_fillers(text: str) -> int:
    tokens = [t.lower() for t in _tokenize(text)]
    return sum(1 for t in tokens if t in GERMAN_FILLER_WORDS)


def _segment_duration(seg: dict) -> float:
    return max(0.0, float(seg["end"]) - float(seg["start"]))


def _longest_monologue(segments: list[dict], speaker: Speaker) -> float:
    """Longest contiguous span where `speaker` holds the floor.

    A monologue continues across adjacent segments by the same speaker as
    long as the gap between them is ≤ silence threshold. A gap above the
    threshold ends the monologue.
    """
    longest = 0.0
    current_start: float | None = None
    current_end: float | None = None
    for seg in segments:
        if seg.get("speaker") != speaker:
            if current_start is not None:
                longest = max(longest, current_end - current_start)
                current_start = current_end = None
            continue
        seg_start = float(seg["start"])
        seg_end = float(seg["end"])
        if current_start is None:
            current_start, current_end = seg_start, seg_end
        elif seg_start - current_end <= _SILENCE_THRESHOLD_SECONDS:
            current_end = max(current_end, seg_end)
        else:
            longest = max(longest, current_end - current_start)
            current_start, current_end = seg_start, seg_end
    if current_start is not None:
        longest = max(longest, current_end - current_start)
    return round(longest, 2)


def _wpm(words: int, seconds: float) -> float:
    if seconds <= 0:
        return 0.0
    return round(words / (seconds / 60.0), 2)


def _silences(segments: list[dict]) -> tuple[int, float]:
    """Count and total seconds of true silence gaps > 2s.

    Overlapping/interrupting segments are merged first so a brief
    interruption inside a longer turn does not falsely register as
    silence on either side of it.
    """
    if not segments:
        return 0, 0.0
    intervals = sorted(
        [(float(s["start"]), float(s["end"])) for s in segments],
        key=lambda t: t[0],
    )
    merged: list[list[float]] = [list(intervals[0])]
    for start, end in intervals[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    count = 0
    total = 0.0
    for prev, curr in zip(merged, merged[1:]):
        gap = curr[0] - prev[1]
        if gap > _SILENCE_THRESHOLD_SECONDS:
            count += 1
            total += gap
    return count, round(total, 2)


def _interruptions(segments: list[dict]) -> int:
    """Number of segments that start before the previous segment ended *and*
    are spoken by a different speaker (i.e., one party talks over the other).
    """
    count = 0
    for prev, curr in zip(segments, segments[1:]):
        if prev.get("speaker") == curr.get("speaker"):
            continue
        if float(curr["start"]) < float(prev["end"]):
            count += 1
    return count


def _patience(segments: list[dict]) -> dict:
    """Mean and max gap from prospect's last utterance to rep's first
    substantive response. Backchannel-aware: segments by the rep that are
    pure acknowledgments do not reset the patience timer, and backchannel
    segments by any speaker are transparent when extending a prospect turn.

    Returns mean_seconds, max_seconds, and n_transitions (number of
    prospect→rep handoffs measured).
    """
    gaps: list[float] = []
    i = 0
    while i < len(segments):
        seg = segments[i]
        if seg.get("speaker") != "prospect":
            i += 1
            continue

        # Walk to the end of this prospect turn. Backchannel interjections
        # by other speakers are transparent and do not end the turn.
        prospect_end = float(seg["end"])
        j = i + 1
        while j < len(segments):
            nxt = segments[j]
            nxt_sp = nxt.get("speaker")
            if nxt_sp == "prospect":
                prospect_end = max(prospect_end, float(nxt["end"]))
                j += 1
            elif _is_backchannel(nxt):
                j += 1
            else:
                break

        # From j, find the rep's first non-backchannel response.
        k = j
        while k < len(segments):
            cand = segments[k]
            if cand.get("speaker") == "rep" and not _is_backchannel(cand):
                gap = float(cand["start"]) - prospect_end
                if gap >= 0.0:
                    gaps.append(gap)
                break
            k += 1

        i = j  # resume outer scan after the end of this prospect turn

    if not gaps:
        return {"mean_seconds": 0.0, "max_seconds": 0.0, "n_transitions": 0}
    return {
        "mean_seconds": round(sum(gaps) / len(gaps), 3),
        "max_seconds": round(max(gaps), 3),
        "n_transitions": len(gaps),
    }


def _longest_monologue_l2(segments: list[dict], speaker: str) -> float:
    """Like _longest_monologue but backchannel segments by other speakers
    are transparent — they do not end the current speaker's floor hold.
    """
    longest = 0.0
    current_start: float | None = None
    current_end: float | None = None
    for seg in segments:
        seg_speaker = seg.get("speaker")
        if seg_speaker != speaker:
            if _is_backchannel(seg):
                continue  # transparent — floor not yielded
            if current_start is not None:
                longest = max(longest, current_end - current_start)  # type: ignore[operator]
                current_start = current_end = None
            continue
        seg_start = float(seg["start"])
        seg_end = float(seg["end"])
        if current_start is None:
            current_start, current_end = seg_start, seg_end
        elif seg_start - current_end <= _SILENCE_THRESHOLD_SECONDS:  # type: ignore[operator]
            current_end = max(current_end, seg_end)  # type: ignore[type-var]
        else:
            longest = max(longest, current_end - current_start)  # type: ignore[operator]
            current_start, current_end = seg_start, seg_end
    if current_start is not None:
        longest = max(longest, current_end - current_start)  # type: ignore[operator]
    return round(longest, 2)


def _per_attendee(segments: list[dict]) -> dict:
    """Talk metrics broken down by individual attendee (any speaker label).

    Includes every distinct speaker except 'unknown'. Backchannel segments
    by other speakers do not break a speaker's monologue floor hold
    (L2-aware via _longest_monologue_l2).

    Per-attendee keys:
    - talk_share: fraction of total attributable (non-unknown) speaking time
    - longest_monologue_seconds
    - question_count
    - wpm
    """
    speakers: list[str] = sorted(
        {s.get("speaker", "unknown") for s in segments} - {"unknown"}
    )
    if not speakers:
        return {}

    totals: dict[str, dict] = {
        sp: {"time": 0.0, "words": 0, "questions": 0} for sp in speakers
    }
    total_time = 0.0

    for seg in segments:
        sp = seg.get("speaker", "unknown")
        if sp == "unknown":
            continue
        dur = _segment_duration(seg)
        text = seg.get("text", "") or ""
        totals[sp]["time"] += dur
        totals[sp]["words"] += len(_tokenize(text))
        totals[sp]["questions"] += int(_is_question(text))
        total_time += dur

    result: dict[str, dict] = {}
    for sp in speakers:
        t = totals[sp]
        sp_time = t["time"]
        result[sp] = {
            "talk_share": round(sp_time / total_time, 4) if total_time > 0 else 0.0,
            "longest_monologue_seconds": _longest_monologue_l2(segments, sp),
            "question_count": t["questions"],
            "wpm": _wpm(t["words"], sp_time),
        }
    return result


def compute_metrics(segments: Iterable[dict]) -> dict:
    """Compute the Phase 0 deterministic metrics from diarized segments.

    The input must already be diarized — each segment carries a `speaker`
    label of `"rep"`, `"prospect"`, or `"unknown"`. Segments without a
    `speaker` key are treated as `"unknown"`.

    Returns a JSON-serializable dict; persisted as-is into
    `coaching_results.metrics` JSONB.
    """
    segs = sorted(
        [
            {**s, "speaker": s.get("speaker", "unknown")}
            for s in segments
        ],
        key=lambda s: (float(s["start"]), float(s["end"])),
    )

    rep_time = 0.0
    prospect_time = 0.0
    rep_words = 0
    prospect_words = 0
    rep_questions = 0
    prospect_questions = 0
    rep_fillers = 0
    prospect_fillers = 0

    for seg in segs:
        speaker = seg["speaker"]
        dur = _segment_duration(seg)
        text = seg.get("text", "") or ""
        words = len(_tokenize(text))
        is_q = _is_question(text)
        fillers = _count_fillers(text)
        if speaker == "rep":
            rep_time += dur
            rep_words += words
            rep_questions += int(is_q)
            rep_fillers += fillers
        elif speaker == "prospect":
            prospect_time += dur
            prospect_words += words
            prospect_questions += int(is_q)
            prospect_fillers += fillers
        # "unknown" segments contribute to silence/interruption math but not
        # to per-speaker tallies — they're not attributable.

    total_speaking = rep_time + prospect_time
    talk_ratio = (rep_time / total_speaking) if total_speaking > 0 else 0.0

    silence_count, silence_total = _silences(segs)
    interruption_count = _interruptions(segs)

    return {
        "talk_ratio": round(talk_ratio, 4),
        "longest_monologue_seconds": {
            "rep": _longest_monologue(segs, "rep"),
            "prospect": _longest_monologue(segs, "prospect"),
        },
        "wpm_rep": _wpm(rep_words, rep_time),
        "wpm_prospect": _wpm(prospect_words, prospect_time),
        "silence_count": silence_count,
        "silence_total_seconds": silence_total,
        "question_count_rep": rep_questions,
        "question_count_prospect": prospect_questions,
        "filler_word_count": {
            "rep": rep_fillers,
            "prospect": prospect_fillers,
        },
        "interruption_count": interruption_count,
        "patience": _patience(segs),
        "per_attendee": _per_attendee(segs),
    }
