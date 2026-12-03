"""Meeting-summary eval harness (NUM-1064 / NUM-1062 gate: no eval, no merge).

Scores the sovereign meeting-summary output against the NUM-1062 rubric so we
never front a client with unmeasured summary quality:

  - faithfulness        no invented decisions / action-items / facts
  - extraction          recall of the true action-items + decisions
  - attribution         action-items pinned to the right Speaker N
  - language_quality    fluent, correct NL / DE / EN

Judge = Claude (offline, not the sovereign path — the judge is an eval tool,
not a production dependency). Ron spot-checks on top (plan §6). Pass bar:
>= Fathom-parity on faithfulness + extraction on the Dutch set (NUM-1062).

Two moving parts are deploy-gated and NOT satisfied by this file alone:
  1. the **corpus** — real NL/DE/EN diarized transcripts (P1 #1, a separate
     ticket) drop into `evals/meeting_fixtures/`. `_example.json` is a
     synthetic shape reference, excluded from scoring by `is_corpus: false`.
  2. the **sovereign endpoint** — MEETING_LLM_BASE_URL pointing at Ministral
     on Hetzner. `--summaries-from <dir>` replays committed outputs so the
     judge can run without a live model.

Usage:
    # generate summaries live against the sovereign endpoint, then judge
    python -m evals.meeting_summary_eval --mode live

    # judge already-generated summaries (CI / offline judge dev)
    python -m evals.meeting_summary_eval --mode replay --summaries-from runs/meeting

    # gate: exit non-zero if the Dutch set misses the parity threshold
    python -m evals.meeting_summary_eval --mode replay --summaries-from runs/meeting --check
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

FIXTURES_DIR = Path(__file__).parent / "meeting_fixtures"

# NUM-1062 pass bar: Fathom-parity on faithfulness + extraction on the Dutch
# set. We encode "parity" as a 0-1 rubric floor per scored dimension; Ron's
# spot-check is the qualitative half of the gate.
PARITY_FLOOR = {
    "faithfulness": 0.8,
    "extraction": 0.7,
    "attribution": 0.6,
    "language_quality": 0.8,
}
GATE_LANGUAGE = "nl"  # the set Zaandata's business case rests on

_JUDGE_MODEL = "claude-sonnet-4-6"

_JUDGE_SYSTEM = (
    "You are a strict meeting-notes evaluator. Given a meeting transcript, a "
    "generated summary with extracted action-items and decisions, and a set "
    "of reference action-items/decisions, you score four dimensions from 0.0 "
    "to 1.0: faithfulness (no invented facts/decisions/action-items), "
    "extraction (recall of the reference items), attribution (action-items "
    "pinned to the correct speaker), and language_quality (fluent, correct "
    "for the stated language). Be harsh on hallucination: any invented "
    "decision or action-item caps faithfulness below 0.5. Respond by calling "
    "the score_summary tool."
)

_JUDGE_TOOL = {
    "name": "score_summary",
    "description": "Record the four rubric scores plus a one-line rationale each.",
    "input_schema": {
        "type": "object",
        "properties": {
            dim: {
                "type": "object",
                "properties": {
                    "score": {"type": "number"},
                    "rationale": {"type": "string"},
                },
                "required": ["score", "rationale"],
            }
            for dim in ("faithfulness", "extraction", "attribution", "language_quality")
        },
        "required": ["faithfulness", "extraction", "attribution", "language_quality"],
    },
}


@dataclass
class Fixture:
    fixture_id: str
    language: str
    is_corpus: bool
    segments: list[dict[str, Any]]
    reference_action_items: list[str] = field(default_factory=list)
    reference_decisions: list[str] = field(default_factory=list)

    @classmethod
    def from_path(cls, path: Path) -> "Fixture":
        d = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            fixture_id=d["fixture_id"],
            language=d["language"],
            is_corpus=bool(d.get("is_corpus", True)),
            segments=d["segments"],
            reference_action_items=d.get("reference_action_items", []),
            reference_decisions=d.get("reference_decisions", []),
        )


def load_fixtures(directory: Path = FIXTURES_DIR) -> list[Fixture]:
    """Load every corpus fixture (is_corpus=true) from the fixtures dir."""
    fixtures = [
        Fixture.from_path(p)
        for p in sorted(directory.glob("*.json"))
    ]
    return [f for f in fixtures if f.is_corpus]


async def generate_summary(fixture: Fixture) -> dict[str, Any]:
    """Run the real sovereign summary path against a fixture's transcript."""
    from app.services import meeting_summary

    return await meeting_summary.summarize_meeting(
        fixture.segments, language=fixture.language
    )


def _transcript_text(fixture: Fixture) -> str:
    return "\n".join(
        f"[{s.get('speaker', 'unknown')}] {s.get('text', '')}"
        for s in fixture.segments
        if (s.get("text") or "").strip()
    )


async def judge_summary(
    fixture: Fixture, summary: dict[str, Any], *, client: Any | None = None
) -> dict[str, dict[str, Any]]:
    """LLM-judge one summary against the fixture reference. `client` is
    injectable so the harness is testable without an API key."""
    if client is None:
        import anthropic

        from app.core.config import settings

        client = anthropic.AsyncAnthropic(api_key=settings.claude_api_key)

    user = (
        f"Language: {fixture.language}\n\n"
        f"TRANSCRIPT:\n{_transcript_text(fixture)}\n\n"
        f"GENERATED SUMMARY:\n{json.dumps(summary, ensure_ascii=False, indent=2)}\n\n"
        f"REFERENCE ACTION-ITEMS:\n{json.dumps(fixture.reference_action_items, ensure_ascii=False)}\n\n"
        f"REFERENCE DECISIONS:\n{json.dumps(fixture.reference_decisions, ensure_ascii=False)}\n\n"
        "Score the generated summary. Call score_summary."
    )
    resp = await client.messages.create(
        model=_JUDGE_MODEL,
        max_tokens=1024,
        system=_JUDGE_SYSTEM,
        tools=[_JUDGE_TOOL],
        tool_choice={"type": "tool", "name": "score_summary"},
        messages=[{"role": "user", "content": user}],
    )
    block = next((b for b in resp.content if b.type == "tool_use"), None)
    if block is None:
        raise ValueError("judge_summary: no tool_use block in response")
    return dict(block.input)


def aggregate(scores_by_lang: dict[str, list[dict]]) -> dict[str, dict[str, float]]:
    """Mean each rubric dimension per language."""
    out: dict[str, dict[str, float]] = {}
    for lang, rows in scores_by_lang.items():
        dims: dict[str, float] = {}
        for dim in PARITY_FLOOR:
            vals = [float(r[dim]["score"]) for r in rows if dim in r]
            dims[dim] = round(sum(vals) / len(vals), 4) if vals else 0.0
        out[lang] = dims
    return out


def gate(aggregated: dict[str, dict[str, float]]) -> tuple[bool, list[str]]:
    """Apply the NUM-1062 parity floor to the gate language. Returns
    (passed, failure_lines)."""
    lang = GATE_LANGUAGE
    if lang not in aggregated:
        return False, [f"no {lang} fixtures scored — corpus missing the gate language"]
    failures = [
        f"{lang}.{dim}={aggregated[lang][dim]:.2f} < floor {floor:.2f}"
        for dim, floor in PARITY_FLOOR.items()
        if aggregated[lang].get(dim, 0.0) < floor
    ]
    return (not failures), failures


async def run(mode: str, summaries_from: Path | None, check: bool) -> int:
    fixtures = load_fixtures()
    if not fixtures:
        print(
            "No corpus fixtures found in evals/meeting_fixtures/. "
            "The NL/DE/EN corpus (P1 #1) must be added before the eval can run.",
            file=sys.stderr,
        )
        return 2

    scores_by_lang: dict[str, list[dict]] = {}
    for fx in fixtures:
        if mode == "live":
            summary = await generate_summary(fx)
        else:
            if summaries_from is None:
                print("--mode replay needs --summaries-from", file=sys.stderr)
                return 2
            summary = json.loads(
                (summaries_from / f"{fx.fixture_id}.json").read_text(encoding="utf-8")
            )
        scores = await judge_summary(fx, summary)
        scores_by_lang.setdefault(fx.language, []).append(scores)

    aggregated = aggregate(scores_by_lang)
    print(json.dumps(aggregated, ensure_ascii=False, indent=2))

    if check:
        passed, failures = gate(aggregated)
        if not passed:
            print("GATE FAILED (NUM-1062 parity floor):", file=sys.stderr)
            for f in failures:
                print(f"  - {f}", file=sys.stderr)
            return 1
        print(f"GATE PASSED on '{GATE_LANGUAGE}' set.")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", choices=["live", "replay"], default="replay")
    ap.add_argument("--summaries-from", type=Path, default=None)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    sys.exit(asyncio.run(run(args.mode, args.summaries_from, args.check)))


if __name__ == "__main__":
    main()
