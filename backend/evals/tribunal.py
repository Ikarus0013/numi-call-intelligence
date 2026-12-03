"""V3 tribunal eval runner (NUM-850, P3 gate input).

Runs the full L4 tribunal — citation-forced rater → downgrade-only critic
→ synthesis → audit ledger — over the planted-flaw corpus (NUM-841):
every scorable weak case plus every contrast pair's strong timeline. One
JSON record per run lands in `evals/runs/tribunal/`.

The records are committed. CI never calls an LLM: the gate suite
(`tests/test_v3_tribunal_eval.py`) replays the deterministic synthesis
(apply_critic + ledger) from the committed records and asserts the P3
targets — contrast-pair separation, planted-flaw recall, non-degenerate
score distribution, live downgrade telemetry. Same pattern as the
NUM-840 scorecard replay: live runs happen locally with CLAUDE_API_KEY,
CI checks reproducibility and thresholds.

Usage (from cc-intelligence/backend, venv active, CLAUDE_API_KEY set):

    python -m evals.tribunal              # run everything
    python -m evals.tribunal --only FP_DE_01 CP_03
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

import anthropic

from app.services.coaching_v2.critic import apply_critic, critique_rubric
from app.services.coaching_v2.ledger import build_audit_ledger
from app.services.coaching_v2.rater import rate_rubric
from tests.fixtures.v3_planted_flaw_corpus import (
    CONTRAST_PAIRS,
    PLANTED_FLAW_CASES,
)

RECORD_VERSION = 1
RUNS_DIR = Path(__file__).parent / "runs" / "tribunal"

# L0-refusal call types: the tribunal never sees these (trust gates refuse
# upstream), so they are excluded here and covered by the L0 suites.
_REFUSAL_CALL_TYPES = {"no_show", "internal"}

# Bound concurrent Anthropic calls; each unit of work is rater + critic.
# Kept low because the org rate limit is 8k output tokens/min on sonnet
# and each tribunal pass can request up to 2x4096 output tokens.
_MAX_CONCURRENCY = 1

# 429 backoff: the SDK's built-in retries are too short for a per-minute
# token window, so we retry the whole tribunal pass after a cooldown.
_RATE_LIMIT_RETRIES = 5
_RATE_LIMIT_COOLDOWN_SECONDS = 65


def scorable_cases() -> dict[str, Any]:
    return {
        cid: case
        for cid, case in PLANTED_FLAW_CASES.items()
        if case.call_type not in _REFUSAL_CALL_TYPES
    }


async def run_tribunal_once(
    *,
    call_type: str,
    template_id: str,
    timeline: dict[str, Any],
) -> dict[str, Any]:
    """One full tribunal pass. anchors=[] so the eval measures the
    tribunal alone, independent of the anchor library's current contents."""
    rater_output = await rate_rubric(
        call_type=call_type,
        event_timeline=timeline,
        template_id=template_id,
        anchors=[],
    )
    critic_deltas = await critique_rubric(
        rubric_output=rater_output,
        event_timeline=timeline,
    )
    final_output = apply_critic(rater_output, critic_deltas)
    ledger = build_audit_ledger(
        rater_output=rater_output,
        critic_deltas=critic_deltas,
        final_output=final_output,
    )
    return {
        "rater_output": rater_output,
        "critic_deltas": critic_deltas,
        "final_output": final_output,
        "ledger": ledger,
    }


def _write_record(record_id: str, payload: dict[str, Any]) -> Path:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    path = RUNS_DIR / f"{record_id}.json"
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return path


async def main(only: set[str] | None = None, only_missing: bool = False) -> None:
    sem = asyncio.Semaphore(_MAX_CONCURRENCY)
    jobs: list[tuple[str, dict[str, Any]]] = []

    def _skip(record_id: str) -> bool:
        return only_missing and (RUNS_DIR / f"{record_id}.json").exists()

    for cid, case in sorted(scorable_cases().items()):
        if (only and cid not in only) or _skip(cid):
            continue
        jobs.append(
            (
                cid,
                {
                    "record_version": RECORD_VERSION,
                    "record_id": cid,
                    "kind": "weak",
                    "case_id": cid,
                    "pair_id": None,
                    "call_type": case.call_type,
                    "template_id": case.template_id,
                    "_timeline": case.timeline,
                },
            )
        )
    for pair in CONTRAST_PAIRS:
        record_id = f"{pair.pair_id}_strong"
        if (only and pair.pair_id not in only and record_id not in only) or _skip(
            record_id
        ):
            continue
        jobs.append(
            (
                record_id,
                {
                    "record_version": RECORD_VERSION,
                    "record_id": record_id,
                    "kind": "strong",
                    "case_id": pair.weak_case_id,
                    "pair_id": pair.pair_id,
                    "call_type": pair.call_type,
                    "template_id": pair.template_id,
                    "_timeline": pair.strong_timeline,
                },
            )
        )

    async def run_one(record_id: str, meta: dict[str, Any]) -> None:
        async with sem:
            timeline = meta.pop("_timeline")
            for attempt in range(_RATE_LIMIT_RETRIES + 1):
                try:
                    result = await run_tribunal_once(
                        call_type=meta["call_type"],
                        template_id=meta["template_id"],
                        timeline=timeline,
                    )
                    break
                except anthropic.RateLimitError:
                    if attempt == _RATE_LIMIT_RETRIES:
                        raise
                    print(
                        f"{record_id}: rate-limited, cooling down "
                        f"{_RATE_LIMIT_COOLDOWN_SECONDS}s "
                        f"(attempt {attempt + 1}/{_RATE_LIMIT_RETRIES})"
                    )
                    await asyncio.sleep(_RATE_LIMIT_COOLDOWN_SECONDS)
            path = _write_record(record_id, {**meta, **result})
            overall = result["final_output"]["scores"].get("overall")
            stats = result["critic_deltas"]["stats"]
            print(
                f"{record_id}: overall={overall} "
                f"downgrades={stats['downgrade_count']}/{stats['items_reviewed']} "
                f"-> {path.name}"
            )

    await asyncio.gather(*(run_one(rid, meta) for rid, meta in jobs))
    print(f"\n{len(jobs)} records written to {RUNS_DIR}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--only",
        nargs="*",
        default=None,
        help="Restrict to specific case ids / pair ids (e.g. FP_DE_01 CP_03).",
    )
    parser.add_argument(
        "--only-missing",
        action="store_true",
        help="Skip records that already exist (resume after a rate limit).",
    )
    args = parser.parse_args()
    asyncio.run(main(set(args.only) if args.only else None, args.only_missing))
