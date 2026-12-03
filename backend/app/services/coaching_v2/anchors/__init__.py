"""Calibration anchor library (NUM-341, Phase 4a).

Anchors are hand-labeled reference calls that get prepended to the Phase 2
rater prompt as in-context examples. They are the single most reliable
known fix for LLM score inflation: instead of telling the model "be strict",
we show it three reference assessments spanning the score range and let it
imitate.

Each anchor is a JSON file at `_data/<call_id>.json`. The file is the
ground-truth label for one call plus a snapshot of the event timeline the
labels were authored against (so a future event-extractor change cannot
silently invalidate cited_event_ids on existing anchors).

The loader keeps anchors in memory after the first load — they are static
reference data, small, and read on every rater invocation.

Public API:

- `load_anchors()`               → tuple[Anchor, ...] across every label file
- `select_anchors(call_type, n)` → up to `n` anchors for that call type,
                                   spanning the score range. Deterministic.
- `save_anchor(...)`             → write a label to disk (used by the
                                   `/internal/anchor-labeler` UI).
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_DATA_DIR = Path(__file__).parent / "_data"

# Currently-supported label tier vocabulary. Tied 1:1 to the score buckets
# in the issue (best / strong / middle / weak / disaster). The tier is
# carried alongside the numeric `expected_score` so the selector can pick a
# spanning subset by tier without re-bucketing scores at runtime.
LABEL_TIERS = ("best", "strong", "middle", "weak", "disaster")

ANCHOR_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class Anchor:
    """One labeled reference call.

    `expected_assessments` is the full rubric output (item_id + assessment
    + cited_event_ids + rationale) that the rater should produce on this
    call. `event_timeline_snapshot` is the Phase 1 timeline the labels were
    authored against — we ship it back to the rater verbatim so the
    cited_event_ids resolve.
    """

    call_id: str
    call_type: str
    label_tier: str
    expected_score: int
    expected_assessments: tuple[dict[str, Any], ...]
    event_timeline_snapshot: dict[str, Any]
    labeler: str
    labeled_at: str
    notes: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Anchor":
        return cls(
            call_id=str(raw["call_id"]),
            call_type=str(raw["call_type"]),
            label_tier=str(raw["label_tier"]),
            expected_score=int(raw["expected_score"]),
            expected_assessments=tuple(raw.get("expected_assessments") or ()),
            event_timeline_snapshot=dict(raw.get("event_timeline_snapshot") or {}),
            labeler=str(raw.get("labeler") or ""),
            labeled_at=str(raw.get("labeled_at") or ""),
            notes=str(raw.get("notes") or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "anchor_version": ANCHOR_SCHEMA_VERSION,
            "call_id": self.call_id,
            "call_type": self.call_type,
            "label_tier": self.label_tier,
            "expected_score": self.expected_score,
            "expected_assessments": list(self.expected_assessments),
            "event_timeline_snapshot": self.event_timeline_snapshot,
            "labeler": self.labeler,
            "labeled_at": self.labeled_at,
            "notes": self.notes,
        }


_cache_lock = threading.Lock()
_cache: tuple[Anchor, ...] | None = None


def _load_from_disk(data_dir: Path) -> tuple[Anchor, ...]:
    if not data_dir.exists():
        return ()
    anchors: list[Anchor] = []
    for path in sorted(data_dir.glob("*.json")):
        try:
            raw = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            logger.exception("anchors: failed to read %s; skipping", path)
            continue
        if raw.get("label_tier") not in LABEL_TIERS:
            logger.warning(
                "anchors: %s has invalid label_tier=%r; skipping",
                path.name,
                raw.get("label_tier"),
            )
            continue
        try:
            anchors.append(Anchor.from_dict(raw))
        except (KeyError, ValueError, TypeError):
            logger.exception("anchors: malformed anchor file %s; skipping", path)
    return tuple(anchors)


def load_anchors(*, force_reload: bool = False) -> tuple[Anchor, ...]:
    """Return every committed anchor. Cached after first read."""
    global _cache
    with _cache_lock:
        if _cache is None or force_reload:
            _cache = _load_from_disk(_DATA_DIR)
        return _cache


def _spanning_subset(anchors: list[Anchor], n: int) -> list[Anchor]:
    """Pick up to `n` anchors that span the score range.

    Priority order: disaster, weak, middle, strong, best — chosen so a
    3-anchor pick on a fully-labeled set gives the model a low / mid / high
    triple. Within a tier we prefer the anchor with the most assessments
    (richer in-context example) and break ties by call_id for determinism.
    """
    if n <= 0 or not anchors:
        return []

    preferred_order = ("disaster", "weak", "middle", "strong", "best")
    by_tier: dict[str, list[Anchor]] = {tier: [] for tier in LABEL_TIERS}
    for a in anchors:
        by_tier.setdefault(a.label_tier, []).append(a)

    for tier in by_tier:
        by_tier[tier].sort(
            key=lambda a: (-len(a.expected_assessments), a.call_id),
        )

    # Round-robin across preferred tiers until we have n anchors.
    picked: list[Anchor] = []
    tier_cursors = {tier: 0 for tier in preferred_order}
    while len(picked) < n:
        progressed = False
        for tier in preferred_order:
            bucket = by_tier.get(tier) or []
            idx = tier_cursors[tier]
            if idx < len(bucket):
                picked.append(bucket[idx])
                tier_cursors[tier] += 1
                progressed = True
                if len(picked) >= n:
                    break
        if not progressed:
            break

    # Sort the final picks by expected_score ascending so the rater sees
    # disaster → best in order — the calibration ramp is more legible that
    # way and the model's in-context behaviour benefits from the gradient.
    picked.sort(key=lambda a: a.expected_score)
    return picked


def select_anchors(call_type: str | None, n: int = 3) -> list[Anchor]:
    """Pick up to `n` anchors for `call_type`, spanning the score range.

    Falls back to an empty list (not an error) when no anchors are labeled
    for the call type yet — the rater handles that case by skipping anchor
    injection entirely. That is the Phase 4a posture: discovery/demo
    rubrics have no anchors yet and must keep working unchanged.
    """
    ct = (call_type or "").lower() or "cold_call"
    matching = [a for a in load_anchors() if a.call_type == ct]
    return _spanning_subset(matching, n)


def save_anchor(anchor: Anchor, *, data_dir: Path | None = None) -> Path:
    """Write `anchor` to disk and invalidate the in-memory cache.

    Intended for the `/internal/anchor-labeler` UI. The filename is the
    call_id so re-saving the same call overwrites cleanly. Returns the
    path written, so the API layer can echo it back.
    """
    if anchor.label_tier not in LABEL_TIERS:
        raise ValueError(
            f"anchor.label_tier must be one of {LABEL_TIERS}, got {anchor.label_tier!r}"
        )
    target_dir = data_dir or _DATA_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"{anchor.call_id}.json"
    path.write_text(json.dumps(anchor.to_dict(), indent=2, ensure_ascii=False))
    with _cache_lock:
        global _cache
        _cache = None
    return path
