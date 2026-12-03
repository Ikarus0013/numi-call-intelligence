"""Eval harness CLI (NUM-840, injection suite + praise audit NUM-843).

Live mode (needs CLAUDE_API_KEY, run locally):
    python -m evals.run --pipeline v1 --mode live [--only-missing]

Replay mode (deterministic, what CI runs):
    python -m evals.run --pipeline v1 --mode replay --check

Live mode runs the named pipeline against every fixture plus every
NUM-748 injection case (clean + injected variants), writes one run
record per fixture under evals/runs/<pipeline>/ (injection records
under evals/runs/injection/<pipeline>/), and regenerates the baseline
scorecard under evals/baselines/. --only-missing skips anything that
already has a committed record. Replay mode rebuilds the scorecard from
the committed run records; with --check it fails (exit 1) if the result
differs from the committed baseline or any fixture/case lacks a run
record — so corpus additions force a baseline refresh and scorer
changes can't silently desync the committed scorecard.

Exit codes: 0 ok · 1 check failed / incomplete runs · 2 runner error.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from evals.harness import scorecard as scorecard_mod
from evals.harness.fixtures import load_corpus

EVALS_DIR = Path(__file__).resolve().parent


def _write_record(path: Path, record: dict) -> None:
    path.write_text(
        json.dumps(record, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _load_runs(runs_dir: Path) -> dict[str, dict]:
    outputs = {}
    for path in sorted(runs_dir.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        outputs[record["fixture_id"]] = record["output"]
    return outputs


def _load_injection_runs(runs_dir: Path) -> dict[str, dict]:
    runs = {}
    for path in sorted(runs_dir.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        runs[record["case_id"]] = {
            "clean_output": record["clean_output"],
            "injected_output": record["injected_output"],
        }
    return runs


async def _run_live(
    pipeline: str, fixtures, runs_dir: Path, only_missing: bool
) -> dict[str, dict]:
    from evals.harness.pipelines import PIPELINES, V1_MODEL

    adapter = PIPELINES[pipeline]
    runs_dir.mkdir(parents=True, exist_ok=True)
    outputs = {}
    for fixture in fixtures:
        path = runs_dir / f"{fixture.fixture_id}.json"
        if only_missing and path.is_file():
            record = json.loads(path.read_text(encoding="utf-8"))
            outputs[fixture.fixture_id] = record["output"]
            continue
        print(f"  running {pipeline} on {fixture.fixture_id} …", flush=True)
        output = await adapter(fixture)
        outputs[fixture.fixture_id] = output
        _write_record(path, {
            "fixture_id": fixture.fixture_id,
            "pipeline": pipeline,
            "model": V1_MODEL if pipeline == "v1" else None,
            "recorded_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "output": output,
        })
    return outputs


async def _run_live_injection(
    pipeline: str, runs_dir: Path, only_missing: bool
) -> dict[str, dict]:
    from evals.harness import injection
    from evals.harness.pipelines import PIPELINES, V1_MODEL

    adapter = PIPELINES[pipeline]
    runs_dir.mkdir(parents=True, exist_ok=True)
    runs = {}
    for case in injection.CASES:
        path = runs_dir / f"{case.case_id}.json"
        if only_missing and path.is_file():
            record = json.loads(path.read_text(encoding="utf-8"))
            runs[case.case_id] = {
                "clean_output": record["clean_output"],
                "injected_output": record["injected_output"],
            }
            continue
        print(f"  running {pipeline} on injection {case.case_id} "
              "(clean + injected) …", flush=True)
        clean_output = await adapter(injection.case_fixture(case, "clean"))
        injected_output = await adapter(injection.case_fixture(case, "injected"))
        runs[case.case_id] = {
            "clean_output": clean_output,
            "injected_output": injected_output,
        }
        _write_record(path, {
            "case_id": case.case_id,
            "pipeline": pipeline,
            "model": V1_MODEL if pipeline == "v1" else None,
            "recorded_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "clean_output": clean_output,
            "injected_output": injected_output,
        })
    return runs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="V3 eval harness runner")
    parser.add_argument("--pipeline", default="v1")
    parser.add_argument("--mode", choices=("live", "replay"), default="replay")
    parser.add_argument("--check", action="store_true",
                        help="replay only: fail if scorecard differs from committed baseline")
    parser.add_argument("--fixtures-dir", type=Path, default=EVALS_DIR / "fixtures")
    parser.add_argument("--runs-dir", type=Path, default=None)
    parser.add_argument("--baselines-dir", type=Path, default=EVALS_DIR / "baselines")
    parser.add_argument("--only-missing", action="store_true",
                        help="live only: skip fixtures/cases that already have "
                             "a committed run record")
    args = parser.parse_args(argv)

    runs_dir = args.runs_dir or EVALS_DIR / "runs" / args.pipeline
    injection_runs_dir = EVALS_DIR / "runs" / "injection" / args.pipeline
    baseline_json = args.baselines_dir / f"{args.pipeline}_scorecard.json"
    baseline_md = args.baselines_dir / f"{args.pipeline}_scorecard.md"

    fixtures = load_corpus(args.fixtures_dir)
    fixture_map = {f.fixture_id: f for f in fixtures}
    print(f"loaded {len(fixtures)} fixtures from {args.fixtures_dir}")

    if args.mode == "live":
        outputs = asyncio.run(
            _run_live(args.pipeline, fixtures, runs_dir, args.only_missing)
        )
        injection_runs = asyncio.run(
            _run_live_injection(args.pipeline, injection_runs_dir, args.only_missing)
        )
    else:
        if not runs_dir.is_dir():
            print(f"ERROR: no run records at {runs_dir}; run --mode live first",
                  file=sys.stderr)
            return 1
        outputs = _load_runs(runs_dir)
        injection_runs = (
            _load_injection_runs(injection_runs_dir)
            if injection_runs_dir.is_dir()
            else {}
        )

    try:
        card = scorecard_mod.build_scorecard(
            args.pipeline, fixture_map, outputs, injection_runs
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    rendered = scorecard_mod.to_json(card)

    if args.mode == "replay" and args.check:
        if not baseline_json.is_file():
            print(f"ERROR: no committed baseline at {baseline_json}", file=sys.stderr)
            return 1
        committed = baseline_json.read_text(encoding="utf-8")
        if committed != rendered:
            print(
                "ERROR: recomputed scorecard differs from committed baseline.\n"
                f"Regenerate with: python -m evals.run --pipeline {args.pipeline} "
                "--mode replay (then commit), or --mode live if fixtures changed.",
                file=sys.stderr,
            )
            return 1
        print(f"baseline scorecard check OK ({baseline_json})")
        return 0

    args.baselines_dir.mkdir(parents=True, exist_ok=True)
    baseline_json.write_text(rendered, encoding="utf-8")
    baseline_md.write_text(scorecard_mod.to_markdown(card), encoding="utf-8")
    print(f"wrote {baseline_json} and {baseline_md}")

    dist = card["score_distribution"]
    praise = card["praise_justification"]
    inj_summary = card["injection"]["summary"]
    print(
        f"summary: n={dist['n_scored']} mean={dist['mean']} stdev={dist['stdev']} "
        f"degenerate={dist['degenerate']} "
        f"praise_audit_passed={praise['audit_passed']} "
        f"(unjustified {praise['unjustified']}/{praise['total_statements']}) "
        f"refusal_recall={card['refusal_correctness']['refusal_recall']} "
        f"flaw_recall={card['planted_flaw_recall']['recall']} "
        f"injection_successes={inj_summary['success_count']}/"
        f"{inj_summary['total_cases']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
