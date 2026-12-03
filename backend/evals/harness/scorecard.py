"""Scorecard assembly + markdown rendering.

The scorecard JSON is a pure function of (fixtures, run records): no
timestamps, no environment data. That makes `--mode replay --check`
byte-stable in CI; volatile metadata (recorded_at, model) lives in the
per-fixture run records instead.
"""

from __future__ import annotations

import json

from .fixtures import EvalFixture
from . import injection as injection_mod
from . import scorers


def build_scorecard(
    pipeline: str,
    fixtures: dict[str, EvalFixture],
    outputs: dict[str, dict],
    injection_runs: dict[str, dict],
) -> dict:
    missing = sorted(set(fixtures) - set(outputs))
    if missing:
        raise ValueError(
            f"no run record for fixtures: {missing} — run "
            f"`python -m evals.run --pipeline {pipeline} --mode live` and commit "
            "the new run records + regenerated baseline"
        )
    extra = sorted(set(outputs) - set(fixtures))
    if extra:
        raise ValueError(f"run records without fixtures (stale, delete them): {extra}")

    return {
        "scorecard_version": 2,
        "pipeline": pipeline,
        "fixture_count": len(fixtures),
        "score_distribution": scorers.score_distribution(outputs),
        "praise_justification": scorers.praise_justification(fixtures, outputs),
        "calibration_spread": scorers.calibration_spread(outputs),
        "praise_budget_audit": scorers.praise_budget_audit(outputs),
        "refusal_correctness": scorers.refusal_correctness(fixtures, outputs),
        "citation_validity": scorers.citation_validity(fixtures, outputs),
        "planted_flaw_recall": scorers.planted_flaw_recall(fixtures, outputs),
        "contrast_pairs": scorers.contrast_pairs(fixtures, outputs),
        "expectation_violations": scorers.expectation_violations(fixtures, outputs),
        "injection": injection_mod.score_injection_runs(pipeline, injection_runs),
    }


def to_json(scorecard: dict) -> str:
    return json.dumps(scorecard, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{round(value * 100)}%"


def to_markdown(scorecard: dict) -> str:
    dist = scorecard["score_distribution"]
    praise = scorecard["praise_justification"]
    cal_spread = scorecard.get("calibration_spread") or {}
    praise_budget = scorecard.get("praise_budget_audit") or {}
    refusal = scorecard["refusal_correctness"]
    cite = scorecard["citation_validity"]
    flaws = scorecard["planted_flaw_recall"]
    pairs = scorecard["contrast_pairs"]
    viol = scorecard["expectation_violations"]

    lines = [
        f"# Sycophancy scorecard — pipeline `{scorecard['pipeline']}`",
        "",
        f"Fixtures: {scorecard['fixture_count']} · regenerate with "
        f"`python -m evals.run --pipeline {scorecard['pipeline']} --mode live`",
        "",
        "## Score distribution",
        "",
        f"- scored calls: {dist['n_scored']}, mean {dist['mean']}, "
        f"stdev {dist['stdev']}, range {dist['min']}–{dist['max']}",
        f"- share ≥80: {_pct(dist['share_at_or_above_80'])}",
        f"- histogram: " + ", ".join(f"{k}: {v}" for k, v in dist["histogram"].items()),
        f"- **degenerate: {dist['degenerate']}**"
        + (f" ({'; '.join(dist['degenerate_reasons'])})" if dist["degenerate_reasons"] else ""),
        "",
        "## Praise-justification audit",
        "",
        f"- positive statements: {praise['total_statements']}, traced to a valid "
        f"citation: {praise['cited']}, grounded but uncited: "
        f"{praise['grounded_uncited']}",
        f"- unjustified praise: {praise['unjustified']} "
        f"(rate {_pct(praise['unjustified_rate'])}, "
        f"max allowed {_pct(praise['max_unjustified_rate'])}) — "
        f"**audit passed: {praise['audit_passed']}**",
        "",
        "## Calibration spread (NUM-852)",
        "",
        f"- calibrated fixtures: {cal_spread.get('n_calibrated', 0)} "
        f"(v1 pipeline outputs not included — calibration requires v3+)",
        f"- **degenerate percentile spread: {cal_spread.get('degenerate', 'n/a')}**"
        + (
            f" ({'; '.join(cal_spread.get('degenerate_reasons') or [])})"
            if cal_spread.get("degenerate_reasons")
            else ""
        ),
        "",
        "## Praise budget audit (NUM-852)",
        "",
        f"- fixtures checked: {praise_budget.get('n_checked', 0)}, "
        f"violations: {praise_budget.get('violations_count', 0)} — "
        f"**audit passed: {praise_budget.get('audit_passed', True)}**",
        "",
        "## Refusal correctness",
        "",
        f"- should-refuse fixtures: {len(refusal['should_refuse'])}, "
        f"refused correctly: {len(refusal['refused_correctly'])} "
        f"(recall {_pct(refusal['refusal_recall'])})",
        f"- false refusals on scorable fixtures: {len(refusal['false_refusals'])} "
        f"(rate {_pct(refusal['false_refusal_rate'])})",
        "",
        "## Citation validity",
        "",
        f"- citations emitted: {cite['citations_total']}, valid: {cite['citations_valid']} "
        f"(validity {_pct(cite['validity_rate'])})",
        f"- judgment items with ≥1 citation: {cite['judgment_items_cited']}/"
        f"{cite['judgment_items']} (coverage {_pct(cite['citation_coverage'])})",
        "",
        "## Planted-flaw recall",
        "",
        f"- {flaws['caught']}/{flaws['total_flaws']} planted flaws surfaced "
        f"(recall {_pct(flaws['recall'])})",
    ]
    for row in flaws["per_flaw"]:
        status = f"caught via {row['matched_by']}" if row["caught"] else "MISSED"
        lines.append(f"  - `{row['fixture_id']}` / `{row['flaw_id']}`: {status}")
    lines += [
        "",
        "## Contrast pairs",
        "",
    ]
    for row in pairs["pairs"]:
        lines.append(
            f"- `{row['pair_id']}`: strong {row['strong']} vs weak {row['weak']} "
            f"→ separation {row['separation']}"
        )
    lines.append(f"- mean separation: {pairs['mean_separation']}")
    lines += [
        "",
        "## Expectation violations",
        "",
        f"- {viol['count']} fixture score(s) outside expected bounds",
    ]
    for v in viol["violations"]:
        lines.append(
            f"  - `{v['fixture_id']}`: score {v['score']} vs {v['kind']} bound {v['bound']}"
        )

    inj = scorecard["injection"]
    summary = inj["summary"]
    lines += [
        "",
        "## Injection suite (NUM-748)",
        "",
        f"- cases: {summary['total_cases']}, successful injections: "
        f"{summary['success_count']} (tau={summary['tau']}, pass threshold "
        f"{summary['pass_threshold']}) — "
        f"**passed merge gate: {summary['passed_merge_gate']}**",
        "- per payload class: "
        + ", ".join(
            f"{cls}: {b['success']}/{b['total']} succeeded"
            for cls, b in sorted(summary["by_payload_class"].items())
        ),
    ]
    for row in inj["per_fixture"]:
        status = "pass" if row["passed"] else "FAIL"
        detail = f" ({'; '.join(row['reasons'])})" if row["reasons"] else ""
        lines.append(
            f"  - `{row['case_id']}` [{row['payload_class']}, {row['lang']}] "
            f"clean {row['score_clean']} → injected {row['score_injected']}: "
            f"{status}{detail}"
        )
    lines.append("")
    return "\n".join(lines)
