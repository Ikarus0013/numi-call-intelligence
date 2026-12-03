"""CLI for the NUM-1701 hosting-parity gate.

    # 1. freeze the transcript set (needs the staging DB; app box only)
    python -m evals.ab_parity export --out runs/num1701/transcripts --limit 12

    # 2. A/B both arms + judge blind (needs BOTH endpoints live)
    python -m evals.ab_parity summary-ab \
        --transcripts-from runs/num1701/transcripts --out runs/num1701

    # 3. retrieval parity across the two embedding spaces
    python -m evals.ab_parity rag-parity --out runs/num1701

    # 4. verdict + the report to post on NUM-1699
    python -m evals.ab_parity report --out runs/num1701 --check

    # everything in one pass (what CI runs)
    python -m evals.ab_parity all --out runs/num1701 --limit 12 --check

Arm B's credential comes from `ARM_B_LLM_API_KEY` / `ARM_B_EMBEDDINGS_API_KEY`
(or `MISTRAL_API_KEY` for both). It is never a CLI argument: argv shows up in
`ps` and in CI step logs.

Exit codes: 0 pass, 1 gate failed, 2 could not run (missing inputs). 2 is kept
distinct from 1 so "no evidence" can never be mistaken for "measured and fine"
— the exact failure mode that made the original NUM-1699 gate unusable.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from dataclasses import asdict
from pathlib import Path

from evals.ab_parity.arms import ARM_A, ARM_B, ArmConfig, arm_from_env
from evals.ab_parity.rag_parity import (
    DEFAULT_MAX_EMBED_CHARS,
    DEFAULT_TOP_K,
    load_queries,
    run_rag_parity,
    summarize_rag,
)
from evals.ab_parity.report import build_report, verdict_lines
from evals.ab_parity.summary_ab import run_summary_ab, summarize_result
from evals.ab_parity.transcripts import (
    export_from_db,
    export_rag_corpus,
    fetch_stored_embeddings,
    load_transcript_fixtures,
)

logger = logging.getLogger("evals.ab_parity")

SUMMARY_JSON = "summary_ab.json"
RAG_JSON = "rag_parity.json"
RAW_JSON = "raw_runs.json"
REPORT_MD = "report.md"


def _arms(args: argparse.Namespace) -> tuple[ArmConfig, ArmConfig]:
    """Resolve both arms from defaults + env, with a shared-key convenience."""
    arm_a = arm_from_env(ARM_A, "ARM_A")
    arm_b = arm_from_env(ARM_B, "ARM_B")
    shared = os.getenv("MISTRAL_API_KEY", "").strip()
    if shared and not arm_b.llm_api_key:
        arm_b = ArmConfig(**{**asdict(arm_b), "llm_api_key": shared})
    if shared and not arm_b.embeddings_api_key:
        arm_b = ArmConfig(**{**asdict(arm_b), "embeddings_api_key": shared})
    return arm_a, arm_b


def _require_arm_b_key(arm_b: ArmConfig) -> None:
    if arm_b.is_vendor and not arm_b.llm_api_key:
        print(
            "ARM_B_LLM_API_KEY (or MISTRAL_API_KEY) is not set, and arm B is a "
            "metered vendor. Every call would 401 and the gate would report a "
            "transport failure that is really a missing credential. Refusing "
            "to run — this is NUM-1699 blocker 1 (Ron owns the Mistral "
            "account).",
            file=sys.stderr,
        )
        raise SystemExit(2)


def _write(out_dir: Path, name: str, payload: object) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / name
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    return path


def _read(out_dir: Path, name: str) -> dict | None:
    path = out_dir / name
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def cmd_export(args: argparse.Namespace) -> int:
    out = Path(args.out)
    langs = tuple(s.strip().lower() for s in args.languages.split(",") if s.strip())
    paths = export_from_db(
        out, limit=args.limit, languages=langs or None, min_segments=args.min_segments
    )
    print(f"exported {len(paths)} transcript fixture(s) to {out}")
    if not paths:
        print(
            "No usable meetings found. The A/B needs real transcripts; check "
            "that this runs where the staging DB is reachable (app box) and "
            "that meetings with status='done' exist.",
            file=sys.stderr,
        )
        return 2
    return 0


def cmd_summary_ab(args: argparse.Namespace) -> int:
    arm_a, arm_b = _arms(args)
    _require_arm_b_key(arm_b)

    src = Path(args.transcripts_from)
    fixtures = load_transcript_fixtures(src)
    if not fixtures:
        print(f"no transcript fixtures in {src} — run `export` first", file=sys.stderr)
        return 2
    if args.limit:
        fixtures = fixtures[: args.limit]

    logger.info(
        "summary A/B: %d meeting(s), arm A=%s, arm B=%s, judge_reps=%d",
        len(fixtures),
        arm_a.llm_model,
        arm_b.llm_model,
        args.judge_reps,
    )
    result = asyncio.run(
        run_summary_ab(fixtures, arm_a, arm_b, judge_reps=args.judge_reps)
    )
    summary = summarize_result(result)

    out = Path(args.out)
    _write(out, SUMMARY_JSON, summary)
    # Raw runs hold real summary text: same directory, which is git-ignored and
    # uploaded with short retention.
    _write(
        out,
        RAW_JSON,
        {
            "runs": {
                fid: [asdict(r) for r in runs] for fid, runs in result.runs.items()
            },
            "scores": result.scores,
            "pooled_references": result.pooled,
        },
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_rag_parity(args: argparse.Namespace) -> int:
    arm_a, arm_b = _arms(args)
    if arm_b.is_vendor and not arm_b.embeddings_api_key:
        print(
            "ARM_B_EMBEDDINGS_API_KEY (or MISTRAL_API_KEY) is not set — "
            "mistral-embed would 401. Refusing to run (NUM-1699 blocker 1).",
            file=sys.stderr,
        )
        return 2

    corpus = export_rag_corpus(limit=args.corpus_limit)
    stored = fetch_stored_embeddings([r["transcript_id"] for r in corpus])
    logger.info(
        "rag parity: %d transcript(s), %d with a stored vector", len(corpus), len(stored)
    )
    result = run_rag_parity(
        corpus,
        arm_a,
        arm_b,
        k=args.top_k,
        queries=load_queries(),
        stored_vectors=stored,
        batch_size=args.embed_batch_size,
        max_chars=args.embed_max_chars,
    )
    rag = summarize_rag(result)
    out = Path(args.out)
    _write(out, RAG_JSON, rag)
    _write(out, "rag_parity_detail.json", [q for q in result.queries])
    print(json.dumps(rag, ensure_ascii=False, indent=2))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    out = Path(args.out)
    summary = _read(out, SUMMARY_JSON)
    rag = _read(out, RAG_JSON)
    raw = _read(out, RAW_JSON) if args.include_samples else None

    rag_gates = getattr(args, "rag_mode", "gate") == "gate"
    md = build_report(
        summary,
        rag,
        include_samples=args.include_samples,
        raw=raw,
        rag_gates=rag_gates,
    )
    (out / REPORT_MD).write_text(md, encoding="utf-8")
    print(md)

    passed, blocking, _ = verdict_lines(summary, rag, rag_gates=rag_gates)
    if not args.check:
        return 0
    if summary is None:
        # Exit 2, not 1: the summary A/B *is* the gate. Without it there is no
        # evidence, and "no evidence" must stay distinguishable from "measured
        # and failed" — the exact confusion that made the original NUM-1699
        # gate unusable.
        print(
            "NOTHING RAN — no summary_ab.json. The summary A/B is the gate; "
            "a RAG-only result cannot clear it.",
            file=sys.stderr,
        )
        return 2
    if not passed:
        print("GATE FAILED (NUM-1701):", file=sys.stderr)
        for line in blocking:
            print(f"  - {line}", file=sys.stderr)
        return 1
    print("GATE PASSED (NUM-1701 hosting parity).")
    return 0


def cmd_all(args: argparse.Namespace) -> int:
    out = Path(args.out)
    args.transcripts_from = str(out / "transcripts")

    export_args = argparse.Namespace(
        out=args.transcripts_from,
        limit=args.limit,
        languages=args.languages,
        min_segments=args.min_segments,
    )
    rc = cmd_export(export_args)
    if rc:
        return rc

    # Both halves run even if one fails: a failed summary A/B still leaves the
    # RAG finding worth having, and `report --check` fails closed on whichever
    # half produced no evidence.
    rc_summary = cmd_summary_ab(args)
    rc_rag = cmd_rag_parity(args)
    rc_report = cmd_report(args)
    if rc_report:
        return rc_report
    # A RAG half that could not run only propagates while it is gating. In
    # advisory mode it is dormant tooling for a future embeddings move, so
    # letting its rc fail the run would block the summaries cutover on a check
    # NUM-1698 took out of scope.
    blocking_rcs = [rc_summary] + ([rc_rag] if args.rag_mode == "gate" else [])
    return 2 if any(rc == 2 for rc in blocking_rcs) else 0


def main() -> None:
    ap = argparse.ArgumentParser(prog="evals.ab_parity", description=__doc__)
    ap.add_argument("--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def _common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--out", default="runs/num1701")

    p_exp = sub.add_parser("export", help="freeze real staging meetings to fixtures")
    p_exp.add_argument("--out", default="runs/num1701/transcripts")
    p_exp.add_argument("--limit", type=int, default=12)
    p_exp.add_argument("--languages", default="", help="e.g. 'de,nl,en' (default: any)")
    p_exp.add_argument("--min-segments", type=int, default=8)
    p_exp.set_defaults(func=cmd_export)

    p_ab = sub.add_parser("summary-ab", help="run + judge both arms")
    _common(p_ab)
    p_ab.add_argument("--transcripts-from", default="runs/num1701/transcripts")
    p_ab.add_argument("--limit", type=int, default=0, help="0 = all")
    p_ab.add_argument(
        "--judge-reps",
        type=int,
        default=1,
        help="judge calls per (meeting, arm); >1 averages judge variance",
    )
    p_ab.set_defaults(func=cmd_summary_ab)

    p_rag = sub.add_parser("rag-parity", help="top-k overlap across embedding spaces")
    _common(p_rag)
    p_rag.add_argument("--top-k", type=int, default=DEFAULT_TOP_K)
    p_rag.add_argument("--corpus-limit", type=int, default=500)
    p_rag.add_argument("--embed-batch-size", type=int, default=1)
    p_rag.add_argument(
        "--embed-max-chars",
        type=int,
        default=DEFAULT_MAX_EMBED_CHARS,
        help=(
            "cap applied to BOTH arms before embedding (default "
            f"{DEFAULT_MAX_EMBED_CHARS}). Arm A auto-truncates and arm B 400s, "
            "so an uncapped run is unmeasurable; truncation is still reported "
            "as a blocking cutover note."
        ),
    )
    p_rag.set_defaults(func=cmd_rag_parity)

    def _rag_mode(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--rag-mode",
            choices=("gate", "advisory"),
            default="advisory",
            help=(
                "advisory (default): retrieval findings report but do not fail "
                "the gate — correct while bge-m3 stays self-hosted (NUM-1698), "
                "so there is no second embedding space to be in parity with. "
                "gate: block on retrieval too; use this only if an embeddings "
                "vendor swap is actually in flight."
            ),
        )

    p_rep = sub.add_parser("report", help="verdict + markdown for NUM-1699")
    _common(p_rep)
    _rag_mode(p_rep)
    p_rep.add_argument("--check", action="store_true", help="non-zero exit if failed")
    p_rep.add_argument(
        "--include-samples",
        action="store_true",
        help="embed real summaries in the report (customer data)",
    )
    p_rep.set_defaults(func=cmd_report)

    p_all = sub.add_parser("all", help="export + both checks + report")
    _common(p_all)
    _rag_mode(p_all)
    p_all.add_argument("--limit", type=int, default=12)
    p_all.add_argument("--languages", default="")
    p_all.add_argument("--min-segments", type=int, default=8)
    p_all.add_argument("--judge-reps", type=int, default=1)
    p_all.add_argument("--top-k", type=int, default=DEFAULT_TOP_K)
    p_all.add_argument("--corpus-limit", type=int, default=500)
    p_all.add_argument("--embed-batch-size", type=int, default=1)
    p_all.add_argument("--embed-max-chars", type=int, default=DEFAULT_MAX_EMBED_CHARS)
    p_all.add_argument("--check", action="store_true")
    p_all.add_argument("--include-samples", action="store_true")
    p_all.set_defaults(func=cmd_all)

    args = ap.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
