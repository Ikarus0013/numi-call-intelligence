"""Paired A/B of the meeting-summary path across two hosting targets.

The comparison, precisely
------------------------
For each meeting: run `summarize_meeting` on arm A, run it on arm B, then judge
each output *pointwise* with the NUM-1062 rubric. Report the per-dimension mean
of (B - A) over meetings where **both** arms produced a summary.

Three properties make the delta attributable to hosting rather than to noise:

* **Paired.** Meetings vary enormously in how summarizable they are, and n is
  small (a dozen). An unpaired comparison of two means would be swamped by
  which meetings landed in which arm; here every meeting contributes its own
  (B - A), so meeting difficulty cancels.
* **Blind.** `judge_summary` sees one summary at a time with no arm label, and
  `_judged_payload` strips the arm-diagnostic `dropped_ungrounded` block so
  both arms present an identical key set. Pointwise (not pairwise) judging also
  removes presentation-order bias outright — there is no "first vs second".
* **One judge.** `judge_summary` and `_JUDGE_MODEL` are imported, not copied or
  reconfigured. NUM-1701 is explicit: both arms must share one judge or the
  comparison is void.

The `extraction` dimension and pooled references
------------------------------------------------
The rubric's `extraction` score is recall against `reference_action_items` /
`reference_decisions`, and no gold set exists. Scoring recall against an empty
reference set would make the dimension meaningless noise in both arms.

Instead we pool: the reference set for a meeting is the **union of both arms'
extractions**, deduped on normalized text. This is the standard pooled-
relevance construction (TREC-style), and it is sound here for a reason specific
to this codebase — every extracted item is already `verbatim_quote`-grounded
against the transcript by `meeting_summary._drop_ungrounded_items`, so a pooled
item is not merely "something a model said", it is a claim with a verbatim
anchor in the source. The pool is symmetric (neither arm is privileged) and
needs no human labelling, per the NUM-1701 constraint.

What this does and does not measure, stated plainly: pooled recall measures
each arm against *what the pair between them found*. If both arms miss the same
real action item, neither is penalised. It is a regression detector, not a
quality bar — which is exactly the claim NUM-1699 needs ("no regression vs
current output"), and not a substitute for the absolute NUM-1062 gold-set gate,
which remains an open deliverable.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

from evals.ab_parity.arms import ArmConfig, arm_overrides, build_llm_client
from evals.meeting_summary_eval import (
    PARITY_FLOOR,
    Fixture,
    judge_summary,
)

logger = logging.getLogger(__name__)

RUBRIC_DIMENSIONS = tuple(PARITY_FLOOR)

# Keys dropped before the judge sees a summary. `dropped_ungrounded` is
# per-arm diagnostic metadata (how many fabricated quotes got filtered); it is
# reported separately as a first-class hosting signal, but showing it to the
# judge would hand over a hint that differs systematically between arms.
_UNJUDGED_KEYS = ("dropped_ungrounded",)

_WHITESPACE_RUN = re.compile(r"\s+")


def _normalize_item(text: str) -> str:
    return _WHITESPACE_RUN.sub(" ", (text or "")).strip().lower()


def fixture_shape(fixture: Fixture) -> dict[str, Any]:
    """Transcript shape, carrying no transcript text.

    These are the fields that decide whether a dimension is even *defined* for
    a meeting, so they travel with the scores into the uploaded report. A
    single-speaker transcript cannot exhibit a mis-attribution; counting
    speakers here is what lets a reader separate "the vendor attributed badly"
    from "there was nothing to attribute".
    """
    speakers = {
        (seg.get("speaker") or "unknown")
        for seg in fixture.segments
        if (seg.get("text") or "").strip()
    }
    return {
        "language": fixture.language,
        "n_segments": len(fixture.segments),
        "n_speakers": len(speakers),
        "transcript_chars": sum(
            len((seg.get("text") or "").strip()) for seg in fixture.segments
        ),
    }


def _dimension_defined(
    dim: str,
    meta: dict[str, Any],
    judged_items: dict[str, dict[str, int]],
) -> bool:
    """Does this meeting actually contain the thing `dim` scores?

    `attribution` is the only rubric dimension with a hard precondition. Per
    `meeting_summary_eval`, it scores "action-items pinned to the right Speaker
    N", so it needs two things to exist: at least one action item in *both*
    arms' summaries (nothing to pin otherwise, and a one-sided comparison is
    not a delta), and at least two speakers in the transcript (with one
    speaker every possible pinning is correct). When either is missing the
    judge is scoring an absence, and whatever number it returns is noise that a
    worst-case bound will eventually trip on.

    `faithfulness` and `language_quality` apply to any prose, and `extraction`
    is pooled recall which is deliberately defined (and vacuously 1.0) on an
    empty pool, so both are always considered defined. The empty-pool case is
    surfaced through `pooled_action_items` instead.
    """
    if dim != "attribution":
        return True
    if int(meta.get("n_speakers") or 0) < 2:
        return False
    counts = [c.get("action_items", 0) for c in judged_items.values()]
    return bool(counts) and min(counts) > 0


@dataclass
class ArmRun:
    """One arm's attempt at one meeting."""

    arm: str
    fixture_id: str
    ok: bool
    latency_s: float
    summary: dict[str, Any] | None = None
    error: str | None = None

    @property
    def action_items(self) -> list[dict[str, Any]]:
        return list((self.summary or {}).get("action_items") or [])

    @property
    def decisions(self) -> list[dict[str, Any]]:
        return list((self.summary or {}).get("decisions") or [])


@dataclass
class SummaryAbResult:
    arm_a: ArmConfig
    arm_b: ArmConfig
    runs: dict[str, list[ArmRun]] = field(default_factory=dict)
    # fixture_id -> arm -> {dimension -> {score, rationale}}
    scores: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    pooled: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    # fixture_id -> transcript shape (no transcript text). Carried so the
    # scores-only report can say *why* a meeting scored the way it did.
    fixture_meta: dict[str, dict[str, Any]] = field(default_factory=dict)


def _judged_payload(summary: dict[str, Any]) -> dict[str, Any]:
    """The summary as the judge sees it: no arm-distinguishing metadata."""
    return {k: v for k, v in summary.items() if k not in _UNJUDGED_KEYS}


async def _run_one(arm: ArmConfig, fixture: Fixture) -> ArmRun:
    """Summarize one fixture on one arm, converting failure into a result.

    A failed arm is the *finding*, not an exception to propagate: a 401, a
    grammar-unsupported `response_format`, a context overflow or a refusal to
    emit JSON are all exactly the hosting defects this gate exists to catch
    (cf. the num1314 workflow's "record as a first-class result"). So every
    failure is captured per meeting and surfaced as that arm's `ok_rate`.
    """
    from app.services import meeting_summary

    started = time.perf_counter()
    try:
        # `arm_overrides` supplies the model id `_summarize_window` reads from
        # settings; the client supplies the endpoint and credential.
        with arm_overrides(arm):
            client = build_llm_client(arm)
            summary = await meeting_summary.summarize_meeting(
                fixture.segments, language=fixture.language, client=client
            )
        return ArmRun(
            arm=arm.name,
            fixture_id=fixture.fixture_id,
            ok=True,
            latency_s=round(time.perf_counter() - started, 2),
            summary=summary,
        )
    except Exception as exc:  # noqa: BLE001 - failure is a recorded outcome
        logger.warning(
            "arm %s failed on %s: %s: %s",
            arm.name,
            fixture.fixture_id,
            type(exc).__name__,
            exc,
        )
        return ArmRun(
            arm=arm.name,
            fixture_id=fixture.fixture_id,
            ok=False,
            latency_s=round(time.perf_counter() - started, 2),
            error=f"{type(exc).__name__}: {exc}",
        )


def pooled_references(runs: list[ArmRun]) -> dict[str, list[str]]:
    """Union both arms' grounded extractions into a pseudo-gold reference set.

    Dedupe is on normalized text, so "Send the deck" and "send  the deck" pool
    as one item and neither arm is credited twice for the same find. Order is
    first-seen, which keeps the judge prompt stable across reruns for a given
    arm order.
    """
    action_items: list[str] = []
    decisions: list[str] = []
    seen_ai: set[str] = set()
    seen_dec: set[str] = set()
    for run in runs:
        if not run.ok:
            continue
        for item in run.action_items:
            text = (item.get("text") or "").strip()
            key = _normalize_item(text)
            if key and key not in seen_ai:
                seen_ai.add(key)
                action_items.append(text)
        for item in run.decisions:
            text = (item.get("text") or "").strip()
            key = _normalize_item(text)
            if key and key not in seen_dec:
                seen_dec.add(key)
                decisions.append(text)
    return {"action_items": action_items, "decisions": decisions}


def _with_pooled(fixture: Fixture, pooled: dict[str, list[str]]) -> Fixture:
    """A copy of `fixture` carrying the pooled reference set."""
    return Fixture(
        fixture_id=fixture.fixture_id,
        language=fixture.language,
        is_corpus=fixture.is_corpus,
        segments=fixture.segments,
        reference_action_items=list(pooled["action_items"]),
        reference_decisions=list(pooled["decisions"]),
    )


def _mean_scores(samples: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Average repeated judge calls per dimension, keeping one rationale.

    The judge is an LLM, so a single call per (meeting, arm) carries real
    variance; `--judge-reps > 1` averages it down. Rationale comes from the
    first sample — averaged prose would be fiction.
    """
    out: dict[str, dict[str, Any]] = {}
    for dim in RUBRIC_DIMENSIONS:
        values = [
            float(s[dim]["score"]) for s in samples if dim in s and "score" in s[dim]
        ]
        if not values:
            continue
        out[dim] = {
            "score": round(sum(values) / len(values), 4),
            "rationale": samples[0].get(dim, {}).get("rationale", ""),
            "reps": len(values),
            "spread": round(max(values) - min(values), 4) if len(values) > 1 else 0.0,
        }
    return out


async def _judge_arm(
    fixture: Fixture, run: ArmRun, *, reps: int, client: Any | None
) -> dict[str, dict[str, Any]]:
    samples: list[dict[str, Any]] = []
    for _ in range(max(1, reps)):
        samples.append(
            await judge_summary(
                fixture, _judged_payload(run.summary or {}), client=client
            )
        )
    return _mean_scores(samples)


async def run_summary_ab(
    fixtures: list[Fixture],
    arm_a: ArmConfig,
    arm_b: ArmConfig,
    *,
    judge_reps: int = 1,
    judge_client: Any | None = None,
) -> SummaryAbResult:
    """Generate on both arms, then judge blind. Returns raw per-meeting data.

    Arms run sequentially per meeting rather than concurrently, on purpose:
    arm A is a 2-core CPU box shared with the embeddings server, and firing
    both arms at once would let arm B's latency and arm A's contention
    contaminate each other. Correctness of the scores does not depend on it,
    but the latency numbers in the report would otherwise be meaningless.
    """
    result = SummaryAbResult(arm_a=arm_a, arm_b=arm_b)

    for fixture in fixtures:
        run_a = await _run_one(arm_a, fixture)
        run_b = await _run_one(arm_b, fixture)
        runs = [run_a, run_b]
        result.runs[fixture.fixture_id] = runs
        result.fixture_meta[fixture.fixture_id] = fixture_shape(fixture)

        pooled = pooled_references(runs)
        result.pooled[fixture.fixture_id] = pooled
        judged_fixture = _with_pooled(fixture, pooled)

        per_arm: dict[str, dict[str, Any]] = {}
        for run in runs:
            if not run.ok:
                continue
            per_arm[run.arm] = await _judge_arm(
                judged_fixture, run, reps=judge_reps, client=judge_client
            )
        result.scores[fixture.fixture_id] = per_arm

        logger.info(
            "%s: A=%s B=%s (pooled: %d action-items, %d decisions)",
            fixture.fixture_id,
            "ok" if run_a.ok else "FAIL",
            "ok" if run_b.ok else "FAIL",
            len(pooled["action_items"]),
            len(pooled["decisions"]),
        )

    return result


def _assert_blind(result: SummaryAbResult) -> list[str]:
    """Sanity-check that no arm identifier can reach the judge.

    Cheap, and it would catch the one bug that silently voids the whole
    exercise: a model id or endpoint leaking into the summary text (e.g. via a
    model that echoes its own name) and letting the judge infer the arm.
    """
    leaks: list[str] = []
    tokens = {
        t.lower()
        for t in (
            result.arm_a.name,
            result.arm_b.name,
            result.arm_a.llm_model,
            result.arm_b.llm_model,
            result.arm_a.llm_base_url,
            result.arm_b.llm_base_url,
        )
        if t
    }
    for fixture_id, runs in result.runs.items():
        for run in runs:
            if not run.ok:
                continue
            blob = json.dumps(
                _judged_payload(run.summary or {}), ensure_ascii=False
            ).lower()
            for token in tokens:
                if token in blob:
                    leaks.append(f"{fixture_id}/{run.arm}: judged payload contains {token!r}")
    return leaks


def summarize_result(result: SummaryAbResult) -> dict[str, Any]:
    """Aggregate raw runs into the numbers the verdict is computed from."""
    arm_names = [result.arm_a.name, result.arm_b.name]
    total = len(result.runs)

    ok_rate: dict[str, float] = {}
    latency: dict[str, float | None] = {}
    dropped: dict[str, int] = {}
    errors: dict[str, list[str]] = {}
    for name in arm_names:
        runs = [r for rs in result.runs.values() for r in rs if r.arm == name]
        oks = [r for r in runs if r.ok]
        ok_rate[name] = round(len(oks) / total, 4) if total else 0.0
        latency[name] = (
            round(sorted(r.latency_s for r in oks)[len(oks) // 2], 2) if oks else None
        )
        dropped[name] = sum(
            int((r.summary or {}).get("dropped_ungrounded", {}).get("action_items", 0))
            + int((r.summary or {}).get("dropped_ungrounded", {}).get("decisions", 0))
            for r in oks
        )
        errors[name] = sorted({r.error for r in runs if r.error})

    # Paired set: only meetings both arms summarized. Meetings where either arm
    # failed are excluded from the score delta (they are counted in ok_rate
    # instead) — scoring an arm against a meeting its counterpart never
    # attempted would break the pairing the whole design rests on.
    paired = [
        fid
        for fid, per_arm in result.scores.items()
        if all(name in per_arm and per_arm[name] for name in arm_names)
    ]

    # Per-meeting detail, scores only. The aggregate alone cannot be acted on:
    # a worst-case delta that trips MAX_WORST_REGRESSION has to be traceable to
    # a named meeting before anyone can say whether it is a real regression or
    # a dimension being scored on a meeting that does not contain it.
    per_meeting: list[dict[str, Any]] = []
    for fid in sorted(result.runs):
        per_arm = result.scores.get(fid) or {}
        judged_counts = {
            run.arm: {
                "action_items": len(run.action_items),
                "decisions": len(run.decisions),
            }
            for run in result.runs[fid]
            if run.ok
        }
        dims: dict[str, dict[str, Any]] = {}
        for dim in RUBRIC_DIMENSIONS:
            a_row = (per_arm.get(arm_names[0]) or {}).get(dim)
            b_row = (per_arm.get(arm_names[1]) or {}).get(dim)
            if not a_row or not b_row:
                continue
            a, b = float(a_row["score"]), float(b_row["score"])
            dims[dim] = {"a": a, "b": b, "delta": round(b - a, 4)}
        pooled = result.pooled.get(fid) or {}
        per_meeting.append(
            {
                "fixture_id": fid,
                **(result.fixture_meta.get(fid) or {}),
                "paired": fid in paired,
                "pooled_action_items": len(pooled.get("action_items") or []),
                "pooled_decisions": len(pooled.get("decisions") or []),
                "judged_items": judged_counts,
                "undefined_dimensions": sorted(
                    dim
                    for dim in dims
                    if not _dimension_defined(
                        dim, result.fixture_meta.get(fid) or {}, judged_counts
                    )
                ),
                "dimensions": dims,
            }
        )
    by_fixture = {row["fixture_id"]: row for row in per_meeting}

    per_dimension: dict[str, dict[str, Any]] = {}
    for dim in RUBRIC_DIMENSIONS:
        a_vals, b_vals, deltas = [], [], []
        for fid in paired:
            per_arm = result.scores[fid]
            if dim not in per_arm[arm_names[0]] or dim not in per_arm[arm_names[1]]:
                continue
            a = float(per_arm[arm_names[0]][dim]["score"])
            b = float(per_arm[arm_names[1]][dim]["score"])
            a_vals.append(a)
            b_vals.append(b)
            deltas.append((b - a, fid))
        if not deltas:
            continue
        worst, worst_fid = min(deltas, key=lambda pair: pair[0])
        flat = [d for d, _ in deltas]
        # Same statistic over only the meetings where this dimension is
        # defined. Reported alongside, never instead of: the primary numbers
        # and every threshold stay computed over the full paired set, so this
        # cannot quietly turn a failing gate green. It exists to answer "is the
        # outlier a defect or an artifact" with a number instead of a guess.
        defined = [
            (d, fid)
            for d, fid in deltas
            if dim not in (by_fixture.get(fid, {}).get("undefined_dimensions") or [])
        ]
        per_dimension[dim] = {
            "arm_a_mean": round(sum(a_vals) / len(a_vals), 4),
            "arm_b_mean": round(sum(b_vals) / len(b_vals), 4),
            "delta_mean": round(sum(flat) / len(flat), 4),
            "delta_worst": round(worst, 4),
            "delta_worst_fixture": worst_fid,
            "delta_worst_undefined": dim
            in (by_fixture.get(worst_fid, {}).get("undefined_dimensions") or []),
            "n_paired": len(flat),
            "n_defined": len(defined),
            "delta_mean_defined": (
                round(sum(d for d, _ in defined) / len(defined), 4) if defined else None
            ),
            "delta_worst_defined": (
                round(min(d for d, _ in defined), 4) if defined else None
            ),
            "floor": PARITY_FLOOR[dim],
        }

    return {
        "per_meeting": per_meeting,
        "arms": {
            "a": {"name": result.arm_a.name, "model": result.arm_a.llm_model,
                  "base_url": result.arm_a.llm_base_url},
            "b": {"name": result.arm_b.name, "model": result.arm_b.llm_model,
                  "base_url": result.arm_b.llm_base_url},
        },
        "meetings_total": total,
        "meetings_paired": len(paired),
        "ok_rate": ok_rate,
        "median_latency_s": latency,
        "ungrounded_items_dropped": dropped,
        "errors": errors,
        "per_dimension": per_dimension,
        "blindness_leaks": _assert_blind(result),
    }


def run_sync(
    fixtures: list[Fixture],
    arm_a: ArmConfig,
    arm_b: ArmConfig,
    **kwargs: Any,
) -> SummaryAbResult:
    return asyncio.run(run_summary_ab(fixtures, arm_a, arm_b, **kwargs))
