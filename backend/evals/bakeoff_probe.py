"""Bake-off latency + structured-output probe (NUM-1050 · bars 7 & 8).

The V3 scorecard (`evals.run`) and the tribunal (`evals.tribunal`) already
exercise every *quality* bar of the NUM-1045 §4 eval against whatever model the
LLM wrapper is pointed at (set ``LLM_API_STYLE=openai`` + ``LLM_BASE_URL`` +
``LLM_MODEL_SCORING`` and they run against a candidate vLLM/EU-managed endpoint
unchanged — NUM-1046/1047). Two §4 bars are **not** covered by those runs:

* **Bar 7 — structured-output validity ≥ Claude.** The OpenAI transport raises
  ``ValueError`` when a candidate returns tool-call arguments that are not valid
  JSON (``llm_client._normalize_openai_response``). A full scorecard run already
  surfaces that as a failed fixture, but this probe reports the parse-success
  *rate* directly on the forced-tool scoring path so it lands as a number.
* **Bar 8 — live-hint p50 < 1s.** Nothing in the scorecard/tribunal touches the
  latency-critical live-hints path (``live_coaching_hints``). This probe does,
  and reports p50/p95 wall-clock.

It calls the real production code paths (``live_coaching_hints.generate_hint``
and the eval ``run_v1`` forced-tool scoring adapter) through the same wrapper
seam, so what it measures is what prod would do against the same endpoint.

Usage (from cc-intelligence/backend, venv active, endpoint env set)::

    # against a candidate vLLM endpoint
    LLM_API_STYLE=openai LLM_BASE_URL=http://<gpu-host>:8000/v1 \\
    LLM_API_KEY=EMPTY LLM_MODEL_SCORING=Magistral-Small-24B \\
    LLM_MODEL_LIVE_HINTS=Magistral-Small-24B \\
        python -m evals.bakeoff_probe --label magistral-24b --reps 12

    # Claude baseline column (no endpoint env → Anthropic default path)
    python -m evals.bakeoff_probe --label claude-baseline --reps 12

Emits a JSON line and a human summary. Never writes into evals/runs or
evals/baselines — pure measurement, safe to run on any branch.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from typing import Any

# A representative rolling-transcript excerpt (German B2B, ~ what the live-hints
# path sees mid-call). Kept inline so the probe is self-contained.
_SAMPLE_TRANSCRIPT = (
    "Verkäufer: Vielen Dank, dass Sie sich die Zeit nehmen. Erzählen Sie mir "
    "kurz, wie Sie heute Ihre Vertriebsgespräche auswerten?\n"
    "Kunde: Ehrlich gesagt gar nicht strukturiert. Der Teamleiter hört ab und "
    "zu mal rein, aber das ist Bauchgefühl.\n"
    "Verkäufer: Verstehe. Und was wäre für Sie der Auslöser, das zu ändern?\n"
    "Kunde: Wir verlieren zu viele Deals in der Discovery-Phase und wissen "
    "nicht warum. Aber Budget ist gerade schwierig.\n"
) * 3


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct
    lo = int(k)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


async def _probe_live_hints(reps: int) -> dict[str, Any]:
    """Bar 8: p50/p95 wall-clock of the live-hints forced-tool call."""
    from app.services import live_coaching_hints

    latencies: list[float] = []
    non_null = 0
    for _ in range(reps):
        start = time.perf_counter()
        hint = await live_coaching_hints.generate_hint(
            rolling_transcript=_SAMPLE_TRANSCRIPT, call_type="discovery"
        )
        latencies.append(time.perf_counter() - start)
        if hint is not None:
            non_null += 1
    return {
        "reps": reps,
        "p50_s": round(_percentile(latencies, 0.50), 3),
        "p95_s": round(_percentile(latencies, 0.95), 3),
        "mean_s": round(statistics.mean(latencies), 3) if latencies else None,
        # generate_hint swallows failures into None; a non-null rate < 1.0 means
        # the candidate produced an unusable/invalid hint (parse or empty).
        "usable_hint_rate": round(non_null / reps, 3) if reps else None,
        "target": "p50 < 1.0s",
        "passed": _percentile(latencies, 0.50) < 1.0 if latencies else False,
    }


async def _probe_scoring_parse(reps: int) -> dict[str, Any]:
    """Bar 7: structured-output validity on the forced-tool scoring path.

    Runs the v1 scoring adapter over the eval corpus (capped at ``reps``
    fixtures). A candidate that returns non-JSON tool arguments makes the
    OpenAI transport raise ValueError — counted here as a parse failure.
    """
    from evals.harness.fixtures import load_corpus
    from evals.harness.pipelines import run_v1
    from pathlib import Path

    fixtures = load_corpus(Path(__file__).resolve().parent / "fixtures")[:reps]
    ok = 0
    failures: list[str] = []
    latencies: list[float] = []
    for fixture in fixtures:
        start = time.perf_counter()
        try:
            await run_v1(fixture)
            ok += 1
        except ValueError as exc:
            failures.append(f"{fixture.fixture_id}: {exc}")
        latencies.append(time.perf_counter() - start)
    n = len(fixtures)
    return {
        "fixtures": n,
        "parse_ok": ok,
        "parse_success_rate": round(ok / n, 3) if n else None,
        "failures": failures,
        "p50_s": round(_percentile(latencies, 0.50), 3),
        "target": "parse_success_rate >= 0.99 (guided decoding)",
        "passed": (ok / n) >= 0.99 if n else False,
    }


async def _run(label: str, reps: int) -> dict[str, Any]:
    from app.core.config import settings

    live_hints = await _probe_live_hints(reps)
    scoring = await _probe_scoring_parse(reps)
    return {
        "label": label,
        "endpoint": {
            "api_style": settings.llm_api_style,
            "base_url": settings.llm_base_url or "(anthropic default)",
            "model_scoring": settings.llm_model_scoring,
            "model_live_hints": settings.llm_model_live_hints,
        },
        "bar8_live_hint_latency": live_hints,
        "bar7_structured_output": scoring,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NUM-1050 bake-off latency + parse probe")
    parser.add_argument("--label", required=True, help="candidate label for the report")
    parser.add_argument("--reps", type=int, default=12, help="samples per probe")
    args = parser.parse_args(argv)

    result = asyncio.run(_run(args.label, args.reps))
    print(json.dumps(result, ensure_ascii=False, indent=2))

    lh = result["bar8_live_hint_latency"]
    so = result["bar7_structured_output"]
    print(
        f"\n[{args.label}] "
        f"bar8 live-hint p50={lh['p50_s']}s p95={lh['p95_s']}s "
        f"(target <1s → {'PASS' if lh['passed'] else 'FAIL'}) | "
        f"bar7 parse_rate={so['parse_success_rate']} "
        f"(target ≥0.99 → {'PASS' if so['passed'] else 'FAIL'})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
