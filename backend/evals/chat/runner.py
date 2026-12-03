"""CLI for the NUM-1367 chat-quality gate.

Stages (run from ``cc-intelligence/backend``)::

    # 1. collect answers — on the model box (stdlib-only, no pip install)
    python -m evals.chat.runner run --target box-direct \
        --base-url http://192.0.2.10:8080/v1 [--only-missing] [--cases I-01 ...]

    # 2. judge faithfulness/refusals — anywhere with CLAUDE_API_KEY + anthropic
    python -m evals.chat.runner judge --target box-direct [--only-missing]

    # 3. scorecard — deterministic, offline; writes runs/<target>/scorecard.{json,md}
    python -m evals.chat.runner score --target box-direct

    # CI: recompute the scorecard from committed runs, fail on drift
    python -m evals.chat.runner score --target box-direct --check

    # CI: enforce the bar — exits non-zero on any failed OR null metric,
    # missing/errored run records, or zero-citation answers (no-eval-no-merge)
    python -m evals.chat.runner gate --target box-direct

Run records, judge verdicts and the scorecard are committed — the scorecard on
the ticket must be reproducible from the repo alone.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

from . import scoring, targets

_TARGETS = {"box-direct": targets.box_direct, "service": targets.service}
_DEFAULT_MODEL = "ministral-3-8b-instruct"


def _runs_dir(target: str) -> pathlib.Path:
    d = scoring.RUNS_DIR / target
    d.mkdir(parents=True, exist_ok=True)
    return d


def _select_cases(args) -> list[dict]:
    cases = scoring.load_gold()
    if args.cases:
        wanted = set(args.cases)
        unknown = wanted - {c["case_id"] for c in cases}
        if unknown:
            sys.exit(f"unknown case ids: {sorted(unknown)}")
        cases = [c for c in cases if c["case_id"] in wanted]
    return cases


def cmd_run(args) -> None:
    corpus = scoring.load_corpus()
    out = _runs_dir(args.target)
    fn = _TARGETS[args.target]
    cases = _select_cases(args)
    for i, case in enumerate(cases, 1):
        path = out / f"{case['case_id']}.json"
        if args.only_missing and path.exists():
            continue
        record = fn(case, corpus, base_url=args.base_url, model=args.model, timeout=args.timeout)
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
        status = record["error"] or ("refused" if scoring.is_refusal(record) else "answered")
        print(f"[{i}/{len(cases)}] {case['case_id']}: {status}", flush=True)


def cmd_judge(args) -> None:
    from . import judge  # needs anthropic

    corpus = scoring.load_corpus()
    runs = _runs_dir(args.target)
    out = _runs_dir(f"{args.target}-judge")
    cases = _select_cases(args)
    spot = {c["case_id"] for i, c in enumerate(sorted(cases, key=lambda c: c["case_id"])) if i % 5 == 0}
    for i, case in enumerate(cases, 1):
        vpath = out / f"{case['case_id']}.json"
        if args.only_missing and vpath.exists():
            continue
        rpath = runs / f"{case['case_id']}.json"
        if not rpath.exists():
            print(f"[{i}/{len(cases)}] {case['case_id']}: no run record, skipped", flush=True)
            continue
        record = json.loads(rpath.read_text())
        if record.get("error"):
            print(f"[{i}/{len(cases)}] {case['case_id']}: errored run, skipped", flush=True)
            continue
        verdict = judge.judge_case(case, record, corpus)
        verdict["spot_check"] = case["case_id"] in spot
        vpath.write_text(json.dumps(verdict, ensure_ascii=False, indent=2) + "\n")
        key = "refusal_correct" if verdict["expected_behavior"] == "refuse" else "faithful"
        print(f"[{i}/{len(cases)}] {case['case_id']}: {key}={verdict.get(key)}", flush=True)


def _build_scorecard(target: str) -> dict:
    corpus = scoring.load_corpus()
    runs = scoring.RUNS_DIR / target
    judge_dir = scoring.RUNS_DIR / f"{target}-judge"
    scored, missing = [], []
    judge_records = {}
    for case in scoring.load_gold():
        rpath = runs / f"{case['case_id']}.json"
        if not rpath.exists():
            missing.append(case["case_id"])
            continue
        scored.append(scoring.score_case(case, json.loads(rpath.read_text()), corpus))
        vpath = judge_dir / f"{case['case_id']}.json"
        if vpath.exists():
            judge_records[case["case_id"]] = json.loads(vpath.read_text())
    card = scoring.scorecard(scored, judge_records)
    card["missing_run_records"] = missing
    return card


def cmd_score(args) -> None:
    card = _build_scorecard(args.target)
    runs = _runs_dir(args.target)
    jpath = runs / "scorecard.json"
    mpath = runs / "scorecard.md"
    model = _DEFAULT_MODEL
    for p in runs.glob("*.json"):
        if p.name != "scorecard.json":
            model = json.loads(p.read_text()).get("model") or model
            break
    rendered_json = json.dumps(card, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    rendered_md = scoring.render_markdown(card, target=args.target, model=model)
    if args.check:
        if not jpath.exists():
            sys.exit("scorecard.json missing — run `score` without --check and commit it")
        if jpath.read_text() != rendered_json:
            sys.exit("scorecard drift: committed scorecard.json does not match recomputed one")
        print("scorecard check OK")
        return
    jpath.write_text(rendered_json)
    mpath.write_text(rendered_md)
    print(rendered_md)
    if card["missing_run_records"]:
        print(f"WARNING: {len(card['missing_run_records'])} cases have no run record: "
              f"{card['missing_run_records']}")


def cmd_gate(args) -> None:
    card = _build_scorecard(args.target)
    fails = scoring.gate_failures(card)
    if fails:
        print(f"chat gate: FAIL ({len(fails)} blocking findings)")
        for f in fails:
            print(f"  - {f}")
        sys.exit(1)
    print(f"chat gate: PASS — {card['n_cases']} cases, every bar met")


def main() -> None:
    ap = argparse.ArgumentParser(prog="evals.chat.runner")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="collect answers from a target")
    p_run.add_argument("--target", choices=_TARGETS, required=True)
    p_run.add_argument("--base-url", default="http://192.0.2.10:8080/v1")
    p_run.add_argument("--model", default=_DEFAULT_MODEL)
    p_run.add_argument("--timeout", type=int, default=600)
    p_run.add_argument("--only-missing", action="store_true")
    p_run.add_argument("--cases", nargs="*")
    p_run.set_defaults(func=cmd_run)

    p_judge = sub.add_parser("judge", help="LLM-judge committed run records")
    p_judge.add_argument("--target", choices=_TARGETS, required=True)
    p_judge.add_argument("--only-missing", action="store_true")
    p_judge.add_argument("--cases", nargs="*")
    p_judge.set_defaults(func=cmd_judge)

    p_score = sub.add_parser("score", help="build (or --check) the scorecard")
    p_score.add_argument("--target", choices=_TARGETS, required=True)
    p_score.add_argument("--check", action="store_true")
    p_score.set_defaults(func=cmd_score)

    p_gate = sub.add_parser(
        "gate", help="enforce the bar: non-zero exit on failed/null gate"
    )
    p_gate.add_argument("--target", choices=_TARGETS, required=True)
    p_gate.set_defaults(func=cmd_gate)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
