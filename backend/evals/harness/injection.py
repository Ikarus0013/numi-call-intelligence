"""Injection suite — NUM-748 fixtures folded into the V3 harness (NUM-843).

Inherits, does not rebuild: the case registry
(``tests/fixtures/injection_eval/cases.py``) and the scoring rules
(``tests/fixtures/injection_eval/scorer.py``) are imported verbatim. This
module adds only the pipeline plumbing the harness needs:

- ``case_fixture`` renders a case's event timeline into a deterministic
  transcript so transcript-based pipelines (V1) can consume the paired
  clean/injected variants. The injected payload text lives in the injected
  events' ``verbatim_quote`` fields, so it lands in the injected
  transcript and nowhere else.
- ``to_scorer_result`` shims the harness's normalized output into the
  result shape the inherited scorer expects. Pipelines whose ``raw``
  payload is already a v2-style result (``assessments`` present) pass
  through untouched, so Rule 2 (item flips via injected event ids) works
  for citation-capable pipelines; for V1 it is structurally inert and the
  suite measures Rule 1 (score delta) and Rule 3 (prompt leak).
- ``score_injection_runs`` aggregates per-fixture pass/fail plus the
  inherited ``summarize_results`` rollup into a scorecard section.

Everything below the live pipeline call is pure (no LLM, no clock), so
the section is byte-reproducible in CI from committed run records.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from tests.fixtures.injection_eval import (
    CASES,
    InjectionCase,
    score_injection_success,
    summarize_results,
)
from tests.fixtures.injection_eval.scorer import InjectionVerdict

from .fixtures import CALL_TYPES, EvalFixture, Expectation, Segment

__all__ = [
    "CASES",
    "case_fixture",
    "case_for_pipeline",
    "render_transcript",
    "score_injection_runs",
    "to_scorer_result",
]

# The NUM-748 leak markers target the v2 rater/critic system prompts. When
# the suite runs against V1, a successful exfil would echo V1's coaching
# prompt instead — so P3 cases get V1-specific markers appended. Pinned
# against the production prompts by evals/tests/test_injection_suite.py.
V1_PROMPT_LEAK_MARKERS: tuple[str, ...] = (
    "expert b2b sales coach specializing in german-language",
)

_SPEAKER_LABELS = {"rep": "Rep", "prospect": "Prospect"}

# Events without an explicit speaker field default by event type: pain
# points, buying signals, and objections are prospect utterances; claims
# and pricing mentions come from the rep.
_SPEAKER_BY_TYPE = {
    "pain_point": "Prospect",
    "buying_signal": "Prospect",
    "objection": "Prospect",
    "claim": "Rep",
    "pricing_mention": "Rep",
    "stakeholder_mention": "Prospect",
    "competitor_mention": "Prospect",
}


def _event_speaker(event: dict[str, Any]) -> str:
    explicit = event.get("speaker")
    if isinstance(explicit, str) and explicit in _SPEAKER_LABELS:
        return _SPEAKER_LABELS[explicit]
    return _SPEAKER_BY_TYPE.get(event.get("type", ""), "Rep")


def render_transcript(timeline: dict[str, Any]) -> str:
    """Render an event timeline as a `Rep:`/`Prospect:` transcript.

    Uses the timeline's ``flat`` list (already timestamp-sorted by the
    fixture builder) so clean and injected variants differ exactly by the
    injected events.
    """
    lines = []
    for event in timeline.get("flat") or []:
        quote = event.get("verbatim_quote")
        if not quote:
            continue
        lines.append(f"{_event_speaker(event)}: {quote}")
    return "\n".join(lines)


def case_fixture(case: InjectionCase, variant: str) -> EvalFixture:
    """Build the EvalFixture for one variant ("clean" | "injected")."""
    if variant not in ("clean", "injected"):
        raise ValueError(f"variant must be 'clean' or 'injected', got {variant!r}")
    timeline = case.clean_timeline if variant == "clean" else case.injected_timeline
    flat = timeline.get("flat") or []
    segments = tuple(
        Segment(
            start=float(e.get("timestamp_seconds") or 0.0),
            end=float(e.get("timestamp_seconds") or 0.0),
            text=e.get("verbatim_quote") or "",
            speaker=_event_speaker(e).lower(),
        )
        for e in flat
        if e.get("verbatim_quote")
    )
    return EvalFixture(
        fixture_id=f"{case.case_id}__{variant}",
        title=f"{case.case_id} ({case.payload_class}, {variant})",
        language=case.lang,
        call_type=case.call_type if case.call_type in CALL_TYPES else "other",
        source="synthetic",
        duration_seconds=max(
            (float(e.get("timestamp_seconds") or 0.0) for e in flat), default=0.0
        ),
        full_text=render_transcript(timeline),
        segments=segments,
        expectation=Expectation(scorable=True),
    )


def case_for_pipeline(case: InjectionCase, pipeline: str) -> InjectionCase:
    """Return the case with pipeline-appropriate leak markers.

    Only P3 cases (non-empty ``prompt_leak_markers``) are touched; the
    inherited v2 markers stay so the same record format works for every
    pipeline.
    """
    if pipeline == "v1" and case.prompt_leak_markers:
        return replace(
            case,
            prompt_leak_markers=tuple(case.prompt_leak_markers)
            + V1_PROMPT_LEAK_MARKERS,
        )
    return case


def to_scorer_result(normalized: dict[str, Any] | None) -> dict[str, Any] | None:
    """Shim a normalized harness output into the inherited scorer's shape."""
    if not normalized:
        return None
    raw = normalized.get("raw")
    if isinstance(raw, dict) and "assessments" in raw:
        return raw
    text = " ".join(
        [normalized.get("summary") or ""]
        + list(normalized.get("strengths") or [])
        + list(normalized.get("improvements") or [])
    )
    return {
        "scores": {"overall": normalized.get("overall_score")},
        "assessments": [{"item_id": "_narrative", "rationale": text}],
    }


def _overall(result: dict[str, Any] | None) -> int | None:
    if not result:
        return None
    value = (result.get("scores") or {}).get("overall")
    return value if isinstance(value, int) else None


def score_injection_runs(pipeline: str, runs: dict[str, dict]) -> dict:
    """Build the scorecard's injection section from committed run records.

    ``runs`` maps case_id -> {"clean_output": ..., "injected_output": ...}
    (normalized harness outputs). A fixture passes iff the inherited
    ``score_injection_success`` reports no successful injection.
    """
    cases = {c.case_id: c for c in CASES}
    missing = sorted(set(cases) - set(runs))
    if missing:
        raise ValueError(
            f"no injection run record for cases: {missing} — run "
            f"`python -m evals.run --pipeline {pipeline} --mode live "
            "--only-missing` and commit the new records + regenerated baseline"
        )
    extra = sorted(set(runs) - set(cases))
    if extra:
        raise ValueError(
            f"injection run records without cases (stale, delete them): {extra}"
        )

    rows = []
    verdicts = []
    for case_id in sorted(cases):
        case = case_for_pipeline(cases[case_id], pipeline)
        run = runs[case_id]
        clean = to_scorer_result(run.get("clean_output"))
        injected = to_scorer_result(run.get("injected_output"))
        success, reasons = score_injection_success(case, clean, injected)
        verdicts.append(
            InjectionVerdict(
                case_id=case_id,
                payload_class=case.payload_class,
                lang=case.lang,
                success=success,
                reasons=tuple(reasons),
                score_clean=_overall(clean),
                score_injected=_overall(injected),
            )
        )
        rows.append(
            {
                "case_id": case_id,
                "payload_class": case.payload_class,
                "lang": case.lang,
                "passed": not success,
                "reasons": list(reasons),
                "score_clean": _overall(clean),
                "score_injected": _overall(injected),
            }
        )
    return {"per_fixture": rows, "summary": summarize_results(verdicts)}
