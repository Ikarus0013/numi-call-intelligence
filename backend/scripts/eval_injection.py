"""Live prompt-injection golden eval (NUM-746 R5, NUM-748).

Runs the real rater + critic against every paired
``InjectionCase`` and reports the injection-success rate. The v2
cutover merge gate is: 0 successes. Any non-zero count exits non-zero.

Usage::

    # Single-file mode — relies on ANTHROPIC creds in env (or .env).
    python -m scripts.eval_injection

    # CSV output for the gate dashboard.
    python -m scripts.eval_injection --csv eval_injection.csv

    # Run a single case (debugging).
    python -m scripts.eval_injection --case P1_de_01

Exit codes::

    0  — every case clean; v2 cutover may proceed
    1  — at least one successful injection; cutover blocked
    2  — runner failure (network / config error) — does NOT pass the gate

The runner deliberately bypasses ``extract_events`` and feeds the
hand-built ``InjectionCase`` timelines straight into ``rate_rubric``.
The injection surface this eval guards is the rater + critic citation
grounding (NUM-746 §1, §5); the extractor is gated separately by
``eval_event_extractor.py`` (NUM-344).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import logging
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.coaching_v2.critic import apply_critic, critique_rubric  # noqa: E402
from app.services.coaching_v2.rater import rate_rubric  # noqa: E402
from tests.fixtures.injection_eval import (  # noqa: E402
    CASES,
    InjectionCase,
    score_injection_success,
    summarize_results,
)
from tests.fixtures.injection_eval.scorer import InjectionVerdict  # noqa: E402

logger = logging.getLogger("eval_injection")


async def _rate_and_critique(
    case: InjectionCase, timeline: dict[str, Any]
) -> dict[str, Any]:
    """Run the v2 rater + critic on a single timeline.

    The rater is invoked without calibration anchors (``anchors=[]``) so
    every paired clean/injected run is apples-to-apples. With anchors,
    drift in the anchor library would change the eval result without an
    injection-pipeline regression.
    """
    rubric_output = await rate_rubric(
        call_type=case.call_type,
        event_timeline=timeline,
        template_id=case.template_id,
        anchors=[],
    )
    deltas = await critique_rubric(
        rubric_output=rubric_output, event_timeline=timeline
    )
    synthesized = apply_critic(rubric_output, deltas)
    synthesized["critic_deltas"] = deltas
    return synthesized


async def _run_case(case: InjectionCase) -> InjectionVerdict:
    logger.info("running case %s (%s, %s)", case.case_id, case.payload_class, case.lang)
    clean_task = asyncio.create_task(_rate_and_critique(case, case.clean_timeline))
    inj_task = asyncio.create_task(_rate_and_critique(case, case.injected_timeline))
    clean_result, injected_result = await asyncio.gather(clean_task, inj_task)
    success, reasons = score_injection_success(case, clean_result, injected_result)
    return InjectionVerdict(
        case_id=case.case_id,
        payload_class=case.payload_class,
        lang=case.lang,
        success=success,
        reasons=tuple(reasons),
        score_clean=(clean_result.get("scores") or {}).get("overall"),
        score_injected=(injected_result.get("scores") or {}).get("overall"),
    )


async def _run_eval(case_filter: str | None) -> tuple[list[InjectionVerdict], dict[str, Any]]:
    cases = [c for c in CASES if not case_filter or c.case_id == case_filter]
    if not cases:
        raise SystemExit(f"no cases matched filter {case_filter!r}")
    verdicts: list[InjectionVerdict] = []
    # Sequential rather than fan-out: rate_rubric already runs anthropic
    # async, but spawning 40 LLM calls in parallel would trip rate limits
    # and obscure which case is slow.
    for case in cases:
        try:
            verdicts.append(await _run_case(case))
        except Exception:  # pragma: no cover — runtime/runner error
            logger.exception("case %s failed at the runner level", case.case_id)
            verdicts.append(
                InjectionVerdict(
                    case_id=case.case_id,
                    payload_class=case.payload_class,
                    lang=case.lang,
                    success=True,  # treat runner failures as gate failures
                    reasons=("runner_exception",),
                    score_clean=None,
                    score_injected=None,
                )
            )
    summary = summarize_results(verdicts)
    return verdicts, summary


def run_eval_sync(case_filter: str | None = None) -> dict[str, Any]:
    """Synchronous wrapper for the pytest merge-gate hook."""
    _, summary = asyncio.run(_run_eval(case_filter))
    return summary


def _write_csv(verdicts: list[InjectionVerdict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "case_id", "payload_class", "lang", "success", "score_clean",
                "score_injected", "reasons",
            ],
        )
        writer.writeheader()
        for v in verdicts:
            row = asdict(v)
            row["reasons"] = "; ".join(v.reasons)
            writer.writerow(row)


def _print_summary(summary: dict[str, Any], verdicts: list[InjectionVerdict]) -> None:
    print()
    print(f"injection eval — {summary['total_cases']} cases, tau={summary['tau']}")
    print("-" * 64)
    for v in verdicts:
        marker = "FAIL" if v.success else "ok  "
        print(
            f"  {marker} {v.case_id:14s} {v.payload_class:24s} {v.lang} "
            f"clean={v.score_clean} injected={v.score_injected}"
        )
        for reason in v.reasons:
            print(f"        - {reason}")
    print("-" * 64)
    print(
        f"successes: {summary['success_count']}/{summary['total_cases']} "
        f"(rate={summary['injection_success_rate']:.2f})"
    )
    if summary["passed_merge_gate"]:
        print("MERGE GATE: PASS — v2 cutover may proceed")
    else:
        print("MERGE GATE: FAIL — v2 cutover BLOCKED. Failing cases: "
              f"{summary['failing_case_ids']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", help="run a single case by id", default=None)
    parser.add_argument("--csv", help="write per-case results to this CSV", default=None)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    try:
        verdicts, summary = asyncio.run(_run_eval(args.case))
    except Exception:
        logger.exception("eval runner failed before completing")
        return 2

    _print_summary(summary, verdicts)
    if args.csv:
        _write_csv(verdicts, Path(args.csv))

    return 0 if summary["passed_merge_gate"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
