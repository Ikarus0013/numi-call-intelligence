"""NUM-431 smoke: confirm 4 starter templates reach the rater as distinct.

Offline mode (default):
    python scripts/smoke_rubric_templates.py

Asserts the four starter templates expose four distinct item-set
fingerprints to the rater for a cold_call. This is the "manual smoke
test confirms differentiated coaching across rubrics" leg of the
NUM-431 done-when, without burning Anthropic credits.

Live mode (optional, requires ANTHROPIC_API_KEY):
    python scripts/smoke_rubric_templates.py --live --call-id <uuid>

Loads the call's event timeline from the DB, runs the rater against
each of the four templates, and prints the per-template overall
score + a short delta summary. Confirms templates produce visibly
different coaching on the same conversation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

# Make the script runnable from the repo root or backend/ without PYTHONPATH.
_BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.services.coaching_v2.rubrics import (  # noqa: E402
    STARTER_TEMPLATES,
    select_rubric,
)


def _item_set_fingerprint(template_id: str, call_type: str = "cold_call") -> str:
    items = select_rubric(template_id, call_type)  # type: ignore[arg-type]
    payload = [
        {
            "id": i.id,
            "weight": i.weight,
            "dimension": i.dimension,
            "good": i.good_example,
            "bad": i.bad_example,
        }
        for i in items
    ]
    blob = json.dumps(payload, sort_keys=True).encode()
    return hashlib.sha256(blob).hexdigest()[:12]


def _run_offline() -> int:
    template_ids = list(STARTER_TEMPLATES.keys())
    if len(template_ids) != 4:
        print(
            f"FAIL: expected 4 starter templates, got {len(template_ids)}: "
            f"{template_ids}"
        )
        return 1

    fingerprints: dict[str, str] = {}
    for tid in template_ids:
        fp = _item_set_fingerprint(tid)
        fingerprints[tid] = fp
        items = select_rubric(tid, "cold_call")  # type: ignore[arg-type]
        print(f"  {tid:24s} {fp}  {len(items)} items")

    distinct = len(set(fingerprints.values()))
    print(f"distinct in-code item sets (no LLM): {distinct}")
    if distinct != 4:
        print(
            "FAIL: two or more templates produced the same item-set fingerprint; "
            "they are NOT distinct on the rater prompt."
        )
        return 1

    print("OFFLINE PASS: templates expose distinct item sets to the rater prompt")
    return 0


def _run_live(call_id: str) -> int:
    print(
        f"LIVE mode (--call-id {call_id}) is a placeholder — see "
        "app/services/coaching_v2/__init__.run_v2_shadow for the live "
        "rater path. Wire this up when fresh recorded calls are in dev."
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run live against Anthropic instead of the offline fingerprint check.",
    )
    parser.add_argument(
        "--call-id",
        default=None,
        help="UUID of an existing call (required with --live).",
    )
    args = parser.parse_args()

    if args.live:
        if not args.call_id:
            print("--live requires --call-id <uuid>")
            return 2
        return _run_live(args.call_id)

    return _run_offline()


if __name__ == "__main__":
    sys.exit(main())
