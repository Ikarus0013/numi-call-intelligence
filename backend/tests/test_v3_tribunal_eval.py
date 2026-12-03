"""V3 P3 tribunal eval gate (NUM-850). No eval, no merge.

Deterministic and key-free: asserts the P3 targets against the committed
tribunal run records in `evals/runs/tribunal/` (produced locally by
`python -m evals.tribunal` with a live CLAUDE_API_KEY — same
committed-records pattern as the NUM-840 scorecard replay).

Gated targets:

1. **Coverage** — every scorable corpus case and every contrast pair has
   a committed record.
2. **Replay consistency** — re-running the deterministic synthesis
   (apply_critic + build_audit_ledger) over each record's rater output
   and critic deltas reproduces the committed final output and ledger
   byte-for-byte. Prompts can only be "improved" by regenerating records,
   and scoring-code changes invalidate stale records loudly.
3. **Planted-flaw recall ≥ 0.85** — for each rubric-linked planted flaw,
   the tribunal must NOT award full credit (`yes`) on the affected item.
4. **Contrast-pair separation** — over the rubric-linked pairs (flaws a
   rubric item actually asks about; L2-only flaws are the derived-
   detections layer's job, see `_rubric_linked_pairs`): strong beats weak
   on ≥ 85% of pairs and the mean (strong − weak) overall gap is ≥ 10.
5. **Distribution non-degenerate** — final overall scores across all
   records satisfy the NUM-840 degeneracy thresholds (stdev, range,
   band concentration).
6. **Downgrade telemetry live** — every record carries the critic stats
   block and the corpus shows at least one downgrade overall.
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path

import pytest

from app.services.coaching_v2.critic import apply_critic
from app.services.coaching_v2.ledger import build_audit_ledger
from evals.harness.scorers import (
    DEGENERATE_BAND_SHARE,
    DEGENERATE_RANGE,
    DEGENERATE_STDEV,
)
from tests.fixtures.v3_planted_flaw_corpus import (
    CONTRAST_PAIRS,
    PLANTED_FLAW_CASES,
)

RUNS_DIR = Path(__file__).parent.parent / "evals" / "runs" / "tribunal"

# P3 gate targets (NUM-850). Raising them later is fine; lowering them is
# a board-visible decision, not a code tweak.
PLANTED_FLAW_RECALL_TARGET = 0.85
PAIR_SEPARATION_SHARE_TARGET = 0.85
MEAN_SEPARATION_TARGET = 10.0

_REFUSAL_CALL_TYPES = {"no_show", "internal"}


def _scorable_case_ids() -> list[str]:
    return sorted(
        cid
        for cid, case in PLANTED_FLAW_CASES.items()
        if case.call_type not in _REFUSAL_CALL_TYPES
    )


def _load_records() -> dict[str, dict]:
    if not RUNS_DIR.is_dir():
        pytest.fail(
            f"{RUNS_DIR} missing — run `python -m evals.tribunal` locally "
            "and commit the records. No eval, no merge."
        )
    records = {}
    for path in sorted(RUNS_DIR.glob("*.json")):
        records[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return records


@pytest.fixture(scope="module")
def records() -> dict[str, dict]:
    return _load_records()


def test_every_scorable_case_and_pair_has_a_record(records):
    expected = set(_scorable_case_ids()) | {
        f"{p.pair_id}_strong" for p in CONTRAST_PAIRS
    }
    missing = sorted(expected - set(records))
    assert not missing, f"tribunal records missing for: {missing}"
    stale = sorted(set(records) - expected)
    assert not stale, (
        f"stale tribunal records for retired corpus entries: {stale} — "
        "delete them so the gate only measures the live corpus"
    )


def test_replay_consistency(records):
    # The committed final output and ledger must be exactly what today's
    # deterministic synthesis produces from the committed rater + critic
    # payloads. If scoring code changed semantics, this fails and the
    # records must be regenerated (and the live numbers re-checked).
    for rid, rec in records.items():
        replayed_final = apply_critic(rec["rater_output"], rec["critic_deltas"])
        assert replayed_final == rec["final_output"], (
            f"{rid}: committed final_output does not replay from rater + "
            "critic payloads — regenerate records via `python -m evals.tribunal`"
        )
        replayed_ledger = build_audit_ledger(
            rater_output=rec["rater_output"],
            critic_deltas=rec["critic_deltas"],
            final_output=rec["final_output"],
        )
        assert replayed_ledger == rec["ledger"], f"{rid}: ledger does not replay"


def test_planted_flaw_recall_at_target(records):
    total = 0
    caught = 0
    misses = []
    for cid in _scorable_case_ids():
        case = PLANTED_FLAW_CASES[cid]
        rec = records[cid]
        final_by_id = {
            a["item_id"]: a["assessment"]
            for a in rec["final_output"]["assessments"]
        }
        for flaw in case.flaw_manifest:
            item_id = flaw.rubric_item_affected
            if not item_id or item_id not in final_by_id:
                continue
            total += 1
            # Caught = the tribunal denied full credit on the flawed
            # behavior. `not_assessable` is NOT a catch here: the flaw is
            # observable in the timeline, so refusing to judge it is a miss.
            if final_by_id[item_id] in ("no", "partial"):
                caught += 1
            else:
                misses.append(f"{cid}/{flaw.flaw_type} -> {final_by_id[item_id]}")
    assert total >= 8, f"corpus regression: only {total} rubric-linked flaws"
    recall = caught / total
    assert recall >= PLANTED_FLAW_RECALL_TARGET, (
        f"planted-flaw recall {recall:.2f} < {PLANTED_FLAW_RECALL_TARGET} "
        f"(missed: {misses})"
    )


def _rubric_linked_pairs():
    """Contrast pairs whose planted flaw degrades a rubric item.

    The corpus also plants flaws with no rubric item (no_number_named,
    pain_not_quantified, price_before_value, ...). Those are detected by
    the deterministic L2 derived-detections layer (NUM-848), not by the
    L4 tribunal — a rubric rater structurally cannot separate a pair on a
    dimension no rubric item asks about. Their separation is measured at
    the full-pipeline P3 phase gate (NUM-836); gating the tribunal
    component on them would only reward noise.
    """
    linked = []
    for pair in CONTRAST_PAIRS:
        case = PLANTED_FLAW_CASES[pair.weak_case_id]
        if any(
            f.flaw_type == pair.flaw_type and f.rubric_item_affected
            for f in case.flaw_manifest
        ):
            linked.append(pair)
    return linked


def test_contrast_pair_separation_at_target(records):
    pairs = _rubric_linked_pairs()
    assert len(pairs) >= 6, (
        f"corpus regression: only {len(pairs)} rubric-linked contrast pairs"
    )
    separations = []
    inverted = []
    for pair in pairs:
        weak = records[pair.weak_case_id]["final_output"]["scores"]["overall"]
        strong = records[f"{pair.pair_id}_strong"]["final_output"]["scores"]["overall"]
        assert weak is not None and strong is not None, (
            f"{pair.pair_id}: tribunal produced no overall score "
            f"(weak={weak}, strong={strong})"
        )
        separations.append(strong - weak)
        if strong <= weak:
            inverted.append(f"{pair.pair_id} (weak={weak}, strong={strong})")
    share_separated = sum(1 for s in separations if s > 0) / len(separations)
    mean_separation = statistics.mean(separations)
    assert share_separated >= PAIR_SEPARATION_SHARE_TARGET, (
        f"only {share_separated:.0%} of pairs separated "
        f"(target {PAIR_SEPARATION_SHARE_TARGET:.0%}); inverted: {inverted}"
    )
    assert mean_separation >= MEAN_SEPARATION_TARGET, (
        f"mean separation {mean_separation:.1f} < {MEAN_SEPARATION_TARGET} "
        f"points (per pair: {separations})"
    )


def test_score_distribution_non_degenerate(records):
    values = [
        rec["final_output"]["scores"]["overall"]
        for rec in records.values()
        if rec["final_output"]["scores"]["overall"] is not None
    ]
    assert len(values) >= 4, "too few scored records for a distribution check"
    stdev = statistics.pstdev(values)
    assert stdev >= DEGENERATE_STDEV, f"degenerate: stdev {stdev:.2f}"
    assert max(values) - min(values) >= DEGENERATE_RANGE, (
        f"degenerate: range {max(values) - min(values)}"
    )
    band_counts: dict[int, int] = {}
    for v in values:
        band_counts[v // 10] = band_counts.get(v // 10, 0) + 1
    top_share = max(band_counts.values()) / len(values)
    assert top_share < DEGENERATE_BAND_SHARE, (
        f"degenerate: {top_share:.0%} of scores in one 10-point band"
    )


def test_downgrade_telemetry_live(records):
    total_downgrades = 0
    for rid, rec in records.items():
        stats = rec["critic_deltas"]["stats"]
        for key in (
            "items_reviewed",
            "downgrade_count",
            "downgrade_rate",
            "downgrades_by_verdict",
            "clamped_dimensions",
        ):
            assert key in stats, f"{rid}: critic stats missing {key}"
        assert rec["ledger"]["telemetry"]["critic"] == stats
        total_downgrades += stats["downgrade_count"]
    assert total_downgrades >= 1, (
        "critic confirmed everything across the whole corpus — telemetry "
        "dead or critic regressed to sycophancy"
    )
