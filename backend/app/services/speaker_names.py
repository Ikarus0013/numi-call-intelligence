"""Manual speaker-naming overlay for meetings (NUM-1275).

The meeting-assistant capture paths (upload + browser tab-recorder) have no
in-meeting roster signal — audio only, no DOM — so the diarizer can only ever
emit neutral acoustic labels ("Speaker 1".."Speaker N"; "unknown" for a turn it
could not place). The NUM-1272 spike concluded automatic per-turn naming is not
feasible there. This module is the manual fallback: a user types a real name for
a "Speaker N" and we overlay it at read time onto the transcript, the summary,
and the exports.

Design:
- The overlay is a plain ``{canonical_label: name}`` dict stored on
  ``Meeting.speaker_names``. It is applied at READ time and never rewrites
  ``segments``/``summary`` in place — a re-run (NUM-1160) regenerates those from
  the raw audio, and baking names in would be clobbered; rewriting the summary's
  grounded verbatim quotes would also break their copied-from-transcript
  guarantee. Only labels the user actually named are overridden.
- Names are user-typed display text. On a re-run the pipeline regenerates the
  summary straight from audio and never reads ``speaker_names``, so a name never
  enters an LLM prompt — but we still sanitise (strip control chars/newlines,
  cap length) so a pasted name cannot break the transcript/markdown layout or
  the export. Clearing a name (empty string) drops the entry, reverting to
  "Speaker N".
"""

from __future__ import annotations

import re

# Hard ceiling on a stored name. Long enough for "Dr. Maria von der Heiden-Weber"
# but short enough that a paste can't blow out the transcript pill or a summary
# line. Trimmed, not rejected, so a fat-fingered paste still saves something sane.
MAX_NAME_LEN = 80

# Strip C0/C1 control characters (incl. newlines/tabs) — a name is a single
# inline label, never multi-line, and control chars corrupt exports.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_WHITESPACE = re.compile(r"\s+")


def sanitize_name(raw: object) -> str | None:
    """Normalise one user-typed name. Returns None for empty / clear.

    Collapses whitespace, drops control chars, trims, caps length. A blank or
    whitespace-only value means "clear this speaker's name" and yields None.
    """
    if not isinstance(raw, str):
        return None
    cleaned = _CONTROL_CHARS.sub(" ", raw)
    cleaned = _WHITESPACE.sub(" ", cleaned).strip()
    if not cleaned:
        return None
    return cleaned[:MAX_NAME_LEN].strip()


def normalize_map(raw: object, *, allowed_labels: set[str] | None = None) -> dict[str, str]:
    """Sanitise a submitted ``{label: name}`` map into a clean overlay.

    - Non-dict input yields an empty overlay.
    - Each name is sanitised; entries that sanitise to empty are dropped
      (that is how a caller clears a name).
    - When ``allowed_labels`` is given, labels not present in the meeting's
      transcript are dropped, so a client can't seed names for speakers that
      don't exist.
    """
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for label, value in raw.items():
        if not isinstance(label, str):
            continue
        label = label.strip()
        if not label:
            continue
        if allowed_labels is not None and label not in allowed_labels:
            continue
        name = sanitize_name(value)
        if name is not None:
            out[label] = name
    return out


def labels_in_segments(segments: object) -> list[str]:
    """Distinct acoustic labels in first-appearance order (transcript order)."""
    seen: list[str] = []
    if not isinstance(segments, list):
        return seen
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        label = seg.get("speaker")
        if isinstance(label, str) and label and label not in seen:
            seen.append(label)
    return seen


def roster(segments: object, names: object) -> list[dict]:
    """The speaker roster driving the rename UI.

    One row per distinct label in the transcript, in first-appearance order:
    ``{"label": "Speaker 1", "name": "Ruben" | None, "turns": 12}``. ``name``
    is the current overlay value (None if unnamed). ``turns`` lets the UI order
    or hint by who spoke most.
    """
    names = names if isinstance(names, dict) else {}
    counts: dict[str, int] = {}
    if isinstance(segments, list):
        for seg in segments:
            if isinstance(seg, dict) and isinstance(seg.get("speaker"), str):
                counts[seg["speaker"]] = counts.get(seg["speaker"], 0) + 1
    out: list[dict] = []
    for label in labels_in_segments(segments):
        out.append(
            {
                "label": label,
                "name": names.get(label) or None,
                "turns": counts.get(label, 0),
            }
        )
    return out


def display_name(label: str, names: object) -> str:
    """The name to show for a label, falling back to the label itself."""
    if isinstance(names, dict):
        mapped = names.get(label)
        if isinstance(mapped, str) and mapped.strip():
            return mapped
    return label


def apply_to_segments(segments: object, names: object) -> object:
    """Return a copy of ``segments`` with ``speaker`` swapped for the name.

    Non-destructive: builds new dicts, leaves the input untouched. Used by the
    read-only MCP/transcript endpoints, which have no notion of a colour key and
    just want the display label inline.
    """
    if not isinstance(segments, list) or not isinstance(names, dict) or not names:
        return segments
    out = []
    for seg in segments:
        if isinstance(seg, dict) and isinstance(seg.get("speaker"), str):
            out.append({**seg, "speaker": display_name(seg["speaker"], names)})
        else:
            out.append(seg)
    return out


def _substitute_text(text: str, names: dict[str, str]) -> str:
    """Replace whole-label mentions ("Speaker 2") in prose with the name.

    Longest label first and a right boundary that forbids a trailing word char
    so replacing "Speaker 1" never touches "Speaker 12".
    """
    for label in sorted(names, key=len, reverse=True):
        pattern = re.compile(r"\b" + re.escape(label) + r"\b(?!\w)")
        text = pattern.sub(lambda _m, n=names[label]: n, text)
    return text


def apply_to_summary(summary: object, names: object) -> object:
    """Overlay names onto a summary dict: owner_speaker + prose mentions.

    - ``action_items[].owner_speaker`` is a structured label ("Speaker 2" /
      "unassigned"); mapped directly.
    - the ``summary`` prose and ``key_topics`` may mention "Speaker N" inline;
      substituted by whole-label match.
    - verbatim quotes are left untouched — they are copied from the raw
      transcript and must stay grounded.
    """
    if not isinstance(summary, dict) or not isinstance(names, dict) or not names:
        return summary
    out = dict(summary)

    if isinstance(out.get("summary"), str):
        out["summary"] = _substitute_text(out["summary"], names)

    if isinstance(out.get("key_topics"), list):
        out["key_topics"] = [
            _substitute_text(t, names) if isinstance(t, str) else t
            for t in out["key_topics"]
        ]

    if isinstance(out.get("action_items"), list):
        items = []
        for item in out["action_items"]:
            if isinstance(item, dict) and isinstance(item.get("owner_speaker"), str):
                owner = item["owner_speaker"]
                items.append({**item, "owner_speaker": display_name(owner, names)})
            else:
                items.append(item)
        out["action_items"] = items

    return out
