"""CLI for the NUM-1443 Doer extraction gate (action items + decisions).

Stages (run from ``cc-intelligence/backend``)::

    # 1. collect — runs the REAL extractor on the EU model box (Ministral).
    #    Imports the app, so it runs inside the numi-api image on the box runner,
    #    NOT in a bare python container (unlike the chat box-direct target, which
    #    reimplements the prompt — the doer gate must exercise the shipped
    #    extract_doer_objects, grounding + windowing + dedup and all).
    python -m evals.doer.runner run --target box-direct \
        --base-url http://192.0.2.10:8080/v1 [--only-missing] [--meetings de-call-01 ...]

    # 2. judge — advisory adjudication of the deterministic near-misses.
    #    Off-box, needs CLAUDE_API_KEY + anthropic. RECORDED for human spot-check;
    #    never folded into the gated numbers (the gate stays offline-replayable).
    python -m evals.doer.runner judge --target box-direct [--only-missing]

    # 3. score — deterministic scorecard from committed run records + gold.
    python -m evals.doer.runner score --target box-direct
    python -m evals.doer.runner score --target box-direct --check   # CI: fail on drift

    # 4. gate — enforce the bar: non-zero exit on any failed OR null metric.
    python -m evals.doer.runner gate --target box-direct            # no-eval-no-flag-on

Run records, judge verdicts and the scorecard are committed — the scorecard on
NUM-1443 must be reproducible from the repo alone (``score --check`` proves it),
exactly like the NUM-1367 chat gate.
"""

from __future__ import annotations

import argparse
import json
import sys

from . import corpus, scoring

_TARGETS = ("box-direct",)
_DEFAULT_MODEL = "ministral-3-8b-instruct"


def _runs_dir(target: str):
    d = scoring.RUNS_DIR / target
    d.mkdir(parents=True, exist_ok=True)
    return d


def _select_meeting_ids(args, available: set[str]) -> list[str]:
    if args.meetings:
        wanted = set(args.meetings)
        unknown = wanted - available
        if unknown:
            sys.exit(f"unknown meeting ids: {sorted(unknown)}")
        return sorted(wanted)
    return sorted(available)


# --------------------------------------------------------------------------- #
# 1. collect (live — imports the app + openai; box-only)
# --------------------------------------------------------------------------- #
def cmd_run(args) -> None:
    import asyncio

    from openai import AsyncOpenAI  # noqa: WPS433 — heavy, box-only import

    from app.services.meeting_doer import extract_doer_objects

    corpus_data = corpus.load_corpus()
    out = _runs_dir(args.target)
    client = AsyncOpenAI(base_url=args.base_url, api_key=args.api_key, timeout=args.timeout)

    meeting_ids = _select_meeting_ids(args, set(corpus_data))
    for i, mid in enumerate(meeting_ids, 1):
        path = out / f"{mid}.json"
        if args.only_missing and path.exists():
            continue
        meeting = corpus_data[mid]
        segments = corpus.full_text_to_segments(meeting.get("full_text") or "")
        record = {
            "meeting_id": mid,
            "target": args.target,
            "model": args.model,
            "extracted": {"action_items": [], "decisions": []},
            "error": None,
        }
        try:
            record["extracted"] = asyncio.run(
                extract_doer_objects(
                    segments, language=meeting.get("language"), client=client
                )
            )
        except Exception as exc:  # noqa: BLE001 — record transport/model failure, keep going
            record["error"] = f"{type(exc).__name__}: {exc}"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        n_a = len(record["extracted"].get("action_items") or [])
        n_d = len(record["extracted"].get("decisions") or [])
        status = record["error"] or f"{n_a} actions, {n_d} decisions"
        print(f"[{i}/{len(meeting_ids)}] {mid}: {status}", flush=True)


# --------------------------------------------------------------------------- #
# 2. judge (advisory — off-box, needs anthropic; never gates)
# --------------------------------------------------------------------------- #
def cmd_judge(args) -> None:
    from . import judge  # needs anthropic + CLAUDE_API_KEY

    gold = corpus.load_gold()
    runs = _runs_dir(args.target)
    out = _runs_dir(f"{args.target}-judge")
    meeting_ids = _select_meeting_ids(args, set(gold))
    for i, mid in enumerate(meeting_ids, 1):
        vpath = out / f"{mid}.json"
        if args.only_missing and vpath.exists():
            continue
        rpath = runs / f"{mid}.json"
        if not rpath.exists():
            print(f"[{i}/{len(meeting_ids)}] {mid}: no run record, skipped", flush=True)
            continue
        record = json.loads(rpath.read_text())
        if record.get("error"):
            print(f"[{i}/{len(meeting_ids)}] {mid}: errored run, skipped", flush=True)
            continue
        near_misses = scoring.near_misses(record.get("extracted") or {}, gold[mid])
        if not (near_misses["action_items"] or near_misses["decisions"]):
            verdict = {"meeting_id": mid, "adjudications": [], "note": "no near-misses"}
        else:
            verdict = judge.adjudicate(mid, near_misses)
        vpath.write_text(json.dumps(verdict, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        n = len(verdict.get("adjudications") or [])
        print(f"[{i}/{len(meeting_ids)}] {mid}: {n} near-miss adjudications", flush=True)


# --------------------------------------------------------------------------- #
# 3. score / 4. gate (deterministic — stdlib only, offline replayable)
# --------------------------------------------------------------------------- #
def _score_corpus(target: str):
    """Deterministic per-meeting scores + aggregate + which gold had no record."""
    gold = corpus.load_gold()
    runs = scoring.RUNS_DIR / target
    per_meeting: list[dict] = []
    missing: list[str] = []
    for mid in sorted(gold):
        rpath = runs / f"{mid}.json"
        if not rpath.exists():
            missing.append(mid)
            continue
        record = json.loads(rpath.read_text())
        predicted = record.get("extracted") or {"action_items": [], "decisions": []}
        scored = scoring.score_meeting(predicted, gold[mid])
        scored["meeting_id"] = mid
        scored["errored"] = bool(record.get("error"))
        per_meeting.append(scored)
    metrics = scoring.aggregate(per_meeting)
    return metrics, per_meeting, missing


def _model_of(target: str) -> str:
    runs = scoring.RUNS_DIR / target
    for p in sorted(runs.glob("*.json")):
        if p.name == "scorecard.json":
            continue
        return json.loads(p.read_text()).get("model") or _DEFAULT_MODEL
    return _DEFAULT_MODEL


def _render_markdown(card: dict, *, target: str, model: str) -> str:
    m = card["metrics"]
    fails = card["gate_failures"]

    def cell(key: str) -> str:
        v = m.get(key)
        return "null (no data)" if v is None else f"{v:.3f}"

    lines = [
        f"# Doer extraction scorecard — `{target}` ({model})",
        "",
        f"**Gate: {'PASS ✅' if not fails else 'FAIL ❌'}** · "
        f"{m.get('meetings_scored', 0)} meetings scored"
        + (f" · {len(card['missing_run_records'])} gold meetings missing a run record"
           if card["missing_run_records"] else ""),
        "",
        "| Metric | Value | Bar | Gated |",
        "|---|---|---|---|",
        f"| Action item precision | {cell('action_item_precision')} | >= 0.80 | yes |",
        f"| Action item recall | {cell('action_item_recall')} | >= 0.70 | yes |",
        f"| Decision precision | {cell('decision_precision')} | >= 0.75 | yes |",
        f"| Owner-attribution accuracy | {cell('owner_attribution_accuracy')} | reported | no |",
        "",
    ]
    if fails:
        lines += ["**Blocking findings:**", *[f"- {f}" for f in fails], ""]
    if card["missing_run_records"]:
        lines += [
            "**Gold meetings with no run record (dispatch collect):** "
            + ", ".join(card["missing_run_records"]),
            "",
        ]
    counts = m.get("counts")
    if counts:
        lines += [
            "<details><summary>confusion counts</summary>",
            "",
            "```json",
            json.dumps(counts, indent=2, sort_keys=True),
            "```",
            "</details>",
            "",
        ]
    return "\n".join(lines)


def _build_card(target: str) -> dict:
    metrics, _per, missing = _score_corpus(target)
    return {
        "target": target,
        "metrics": metrics,
        "gate_failures": scoring.gate_failures(metrics),
        "missing_run_records": missing,
    }


def cmd_score(args) -> None:
    card = _build_card(args.target)
    runs = _runs_dir(args.target)
    jpath = runs / "scorecard.json"
    mpath = runs / "scorecard.md"
    rendered_json = json.dumps(card, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.check:
        if not jpath.exists():
            sys.exit("scorecard.json missing — run `score` without --check and commit it")
        if jpath.read_text() != rendered_json:
            sys.exit("scorecard drift: committed scorecard.json != recomputed one")
        print("scorecard check OK")
        return
    rendered_md = _render_markdown(card, target=args.target, model=_model_of(args.target))
    jpath.write_text(rendered_json)
    mpath.write_text(rendered_md + "\n")
    print(rendered_md)
    if card["missing_run_records"]:
        print(
            f"\nWARNING: {len(card['missing_run_records'])} gold meetings have no "
            f"run record: {card['missing_run_records']}"
        )


def cmd_gate(args) -> None:
    card = _build_card(args.target)
    fails = card["gate_failures"]
    if fails:
        print(f"doer gate: FAIL ({len(fails)} blocking findings)")
        for f in fails:
            print(f"  - {f}")
        sys.exit(1)
    print(f"doer gate: PASS — {card['metrics'].get('meetings_scored', 0)} meetings, every bar met")


def main() -> None:
    ap = argparse.ArgumentParser(prog="evals.doer.runner")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="collect extractions from the model box")
    p_run.add_argument("--target", choices=_TARGETS, default="box-direct")
    p_run.add_argument("--base-url", default="http://192.0.2.10:8080/v1")
    p_run.add_argument("--api-key", default="sk-local")
    p_run.add_argument("--model", default=_DEFAULT_MODEL)
    p_run.add_argument("--timeout", type=int, default=900)
    p_run.add_argument("--only-missing", action="store_true")
    p_run.add_argument("--meetings", nargs="*")
    p_run.set_defaults(func=cmd_run)

    p_judge = sub.add_parser("judge", help="advisory near-miss adjudication (recorded, not gated)")
    p_judge.add_argument("--target", choices=_TARGETS, default="box-direct")
    p_judge.add_argument("--only-missing", action="store_true")
    p_judge.add_argument("--meetings", nargs="*")
    p_judge.set_defaults(func=cmd_judge)

    p_score = sub.add_parser("score", help="build (or --check) the scorecard")
    p_score.add_argument("--target", choices=_TARGETS, default="box-direct")
    p_score.add_argument("--check", action="store_true")
    p_score.set_defaults(func=cmd_score)

    p_gate = sub.add_parser("gate", help="enforce the bar: non-zero exit on failed/null gate")
    p_gate.add_argument("--target", choices=_TARGETS, default="box-direct")
    p_gate.set_defaults(func=cmd_gate)

    args = ap.parse_args()
    try:
        args.func(args)
    except FileNotFoundError as exc:
        # No gold / no corpus is a clean fail-closed for the gate, not a crash.
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
