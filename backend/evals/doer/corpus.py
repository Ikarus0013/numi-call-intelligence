"""Corpus + gold loaders and the transcript→segments adapter for the NUM-1443
Doer extraction eval.

Stdlib-only ON PURPOSE — this module is imported by the deterministic
``score``/``gate`` stages and the CI tests, which must run offline with no
model box, no ``openai``, and no ``anthropic``. The live ``run`` stage imports
``extract_doer_objects`` (and hence the app) lazily, never through this module.

Corpus: the same committed 15-meeting fixture corpus the NUM-1367 chat gate
uses (``evals/chat/corpus/*.json``), reused verbatim rather than duplicated so
the two gates never drift onto different transcripts. Each fixture carries a
``full_text`` transcript (``[speaker] utterance`` lines); the doer extractor
wants diarized ``segments``, so :func:`full_text_to_segments` reconstructs them.

Gold: ``gold/cases.json`` — the hand-labeled 10-meeting subset (owner: this
ticket, paired with the ICP Intern; see README.md). Absent until labeled, at
which point ``score``/``gate`` go from "no data → gate fails closed" to a real
scorecard. ``load_gold`` fails loudly rather than inventing an empty gold set.
"""

from __future__ import annotations

import json
import pathlib
import re
from typing import Any

DOER_EVAL_DIR = pathlib.Path(__file__).resolve().parent
# Reuse the chat gate's committed corpus — one source of truth for the shared
# staging-derived meetings, so a corpus edit can't desync the two gates.
CORPUS_DIR = DOER_EVAL_DIR.parent / "chat" / "corpus"
GOLD_FILE = DOER_EVAL_DIR / "gold" / "cases.json"

# A transcript line is `[speaker] utterance` (chat fixtures use a `Speaker:`
# prefix; both render to the same segment). Anything not matching a speaker
# prefix is a continuation of the previous utterance.
_SPEAKER_LINE = re.compile(r"^\s*\[?([A-Za-z][\w .'\-/]{0,40}?)\]?\s*:\s+(.*\S)\s*$")


def load_corpus() -> dict[str, dict[str, Any]]:
    """Load the committed fixture corpus, keyed by ``meeting_id``."""
    corpus: dict[str, dict[str, Any]] = {}
    for path in sorted(CORPUS_DIR.glob("*.json")):
        meeting = json.loads(path.read_text(encoding="utf-8"))
        corpus[meeting["meeting_id"]] = meeting
    if not corpus:
        raise FileNotFoundError(f"no corpus fixtures under {CORPUS_DIR}")
    return corpus


def load_gold() -> dict[str, dict[str, Any]]:
    """Load the hand-labeled gold set, keyed by ``meeting_id``.

    Raises ``FileNotFoundError`` when the gold set has not been labeled yet —
    "no data" must be a loud, gate-failing condition, never a silent empty set
    that a caller could mistake for "nothing to find".
    """
    if not GOLD_FILE.exists():
        raise FileNotFoundError(
            f"{GOLD_FILE} not found — the 10-meeting gold subset is not labeled "
            "yet (see README.md labeling protocol). No gold, no scorecard."
        )
    data = json.loads(GOLD_FILE.read_text(encoding="utf-8"))
    return {m["meeting_id"]: m for m in data.get("meetings", [])}


def full_text_to_segments(full_text: str) -> list[dict[str, Any]]:
    """Reconstruct diarized ``segments`` from a ``[speaker] utterance`` transcript.

    The chat fixtures store the transcript as text, but ``extract_doer_objects``
    consumes the diarized ``[{start, end, text, speaker}]`` shape the pipeline
    feeds it. We rebuild one segment per speaker turn, preserving the exact
    utterance text so the extractor's verbatim-quote grounding still holds. The
    ``start``/``end`` are synthetic monotonic indices — enough for
    ``_timestamp_for_quote`` to pin a quote to a turn; the fixtures carry no
    real audio times and the eval does not score timestamps.
    """
    segments: list[dict[str, Any]] = []
    for raw_line in (full_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _SPEAKER_LINE.match(line)
        if match:
            speaker, text = match.group(1).strip(), match.group(2).strip()
            idx = len(segments)
            segments.append(
                {"start": float(idx), "end": float(idx + 1), "text": text, "speaker": speaker}
            )
        elif segments:
            # Continuation line of a multi-line utterance — append to the turn.
            segments[-1]["text"] = f"{segments[-1]['text']} {line}".strip()
        else:
            # Leading unattributed prose — keep it so its content can still ground.
            segments.append({"start": 0.0, "end": 1.0, "text": line, "speaker": "unknown"})
    return segments
