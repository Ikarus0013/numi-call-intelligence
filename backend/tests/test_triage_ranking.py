"""NUM-862 (D3 + D5): triage ranking determinism + score-context shape.

Pure-function tests over a fixture corpus — no DB, no LLM. The D5
done-when: same inputs → same order, covered incl. a calibrating
(null-percentile) candidate. The cannot_assess partition is covered at
the API layer in tests/test_triage_api.py.
"""

from __future__ import annotations

from app.services.coaching_v2.calibration import EVAL_CORPUS_SCORES
from app.services.triage import (
    WEIGHT_CRITIC_DOWNGRADE,
    WEIGHT_MISSED_BUYING_SIGNAL,
    WEIGHT_UNCONDITIONED_DISCOUNT,
    WEIGHT_UNRESOLVED_OBJECTION,
    build_score_context,
    rank_triage_candidates,
    select_reference,
    triage_components,
)

# ---------------------------------------------------------------------------
# Fixture corpus
# ---------------------------------------------------------------------------


def _timeline(*events: dict) -> dict:
    return {"version": 2, "events_by_type": {}, "flat": list(events)}


def _objection(event_id: str, *, resolved: bool, ts: float = 10.0) -> dict:
    return {
        "type": "objection",
        "event_id": event_id,
        "timestamp_seconds": ts,
        "verbatim_quote": "zu teuer",
        "speaker": "prospect",
        "objection_type": "price",
        "acknowledged_by_rep": True,
        "addressed": True,
        "resolved": resolved,
    }


def _buying_signal(event_id: str, *, rep_response: str, ts: float = 20.0) -> dict:
    return {
        "type": "buying_signal",
        "event_id": event_id,
        "timestamp_seconds": ts,
        "verbatim_quote": "wie wäre die Implementierung?",
        "speaker": "prospect",
        "signal_type": "implementation",
        "rep_response": rep_response,
    }


def _discount(event_id: str, *, conditioned: bool, ts: float = 30.0) -> dict:
    return {
        "type": "discount_moment",
        "event_id": event_id,
        "timestamp_seconds": ts,
        "verbatim_quote": "ich gebe Ihnen 20 Prozent",
        "speaker": "rep",
        "kind": "discount_offered",
        "conditioned": conditioned,
    }


def _critic_deltas(downgrades: int, *, item_id: str = "disc_pain", cited: str = "obj-9") -> dict:
    verdicts = [
        {
            "item_id": item_id,
            "disagreement": "downgrade_to_partial",
            "counter_evidence": "…",
            "cited_event_ids": [cited],
        }
        for _ in range(downgrades)
    ]
    return {
        "version": 1,
        "model": "test",
        "verdicts": verdicts,
        "stats": {
            "items_reviewed": 10,
            "downgrade_count": downgrades,
            "downgrade_rate": downgrades / 10,
            "score_before": 60,
            "score_after": 50,
            "overall_delta": -10,
        },
    }


def _corpus() -> list[dict]:
    """Six calls exercising every composite component.

    Expected composites:
      call-a: 2 unresolved objections           → 6.0
      call-b: 1 missed signal + 1 downgrade     → 4.0
      call-c: 1 uncond. discount + pct band     → 4.0  (ties b, id breaks)
      call-d: calibrating (pct null), score 25  → 2.0  raw-score fallback
      call-e: only downgrades                   → 3.0
      call-f: clean high score                  → 0.0
    """
    return [
        {
            "call_id": "call-a",
            "overall_score": 55,
            "percentile": 0.7,
            "event_timeline": _timeline(
                _objection("obj-1", resolved=False, ts=10),
                _objection("obj-2", resolved=False, ts=40),
                _objection("obj-3", resolved=True, ts=80),
            ),
            "critic_deltas": None,
        },
        {
            "call_id": "call-b",
            "overall_score": 60,
            "percentile": 0.8,
            "event_timeline": _timeline(_buying_signal("bs-1", rep_response="missed")),
            "critic_deltas": _critic_deltas(1),
        },
        {
            "call_id": "call-c",
            "overall_score": 20,
            "percentile": 0.2,
            "event_timeline": _timeline(_discount("disc-1", conditioned=False)),
            "critic_deltas": None,
        },
        {
            "call_id": "call-d",
            "overall_score": 25,
            "percentile": None,  # calibrating: reference unusable
            "event_timeline": _timeline(),
            "critic_deltas": None,
        },
        {
            "call_id": "call-e",
            "overall_score": 50,
            "percentile": 0.6,
            "event_timeline": _timeline(),
            "critic_deltas": _critic_deltas(2, item_id="disc_budget", cited="claim-3"),
        },
        {
            "call_id": "call-f",
            "overall_score": 88,
            "percentile": 0.95,
            "event_timeline": _timeline(
                _objection("obj-4", resolved=True),
                _buying_signal("bs-2", rep_response="capitalized"),
                _discount("disc-2", conditioned=True),
            ),
            "critic_deltas": _critic_deltas(0),
        },
    ]


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------


def test_ranking_order_over_fixture_corpus():
    rows = rank_triage_candidates(_corpus())
    assert [r["call_id"] for r in rows] == [
        "call-a",  # 6.0
        "call-b",  # 4.0, ties call-c, wins on call_id
        "call-c",  # 4.0
        "call-e",  # 3.0
        "call-d",  # 2.0
        "call-f",  # 0.0
    ]
    assert [r["rank"] for r in rows] == [1, 2, 3, 4, 5, 6]


def test_ranking_is_deterministic_under_input_permutation():
    base = rank_triage_candidates(_corpus())
    shuffled = rank_triage_candidates(list(reversed(_corpus())))
    assert base == shuffled
    # And a second identical run returns the identical payload.
    assert base == rank_triage_candidates(_corpus())


def test_reason_payload_event_reason():
    rows = {r["call_id"]: r for r in rank_triage_candidates(_corpus())}

    # Dominant component wins; representative event is the chronologically
    # first matching one.
    reason_a = rows["call-a"]["reason"]
    assert reason_a == {"label": "2 ungelöste Einwände", "event_id": "obj-1"}

    # 2.5 (missed signal) beats 1.5 (downgrade).
    reason_b = rows["call-b"]["reason"]
    assert reason_b["label"] == "1 verpasstes Kaufsignal"
    assert reason_b["event_id"] == "bs-1"
    assert "item_id" not in reason_b


def test_reason_tie_breaks_on_fixed_component_order():
    # call-c: discount (2.0) ties percentile band (2.0); the discount
    # component comes first in the fixed priority order.
    rows = {r["call_id"]: r for r in rank_triage_candidates(_corpus())}
    assert rows["call-c"]["reason"]["label"] == "1 Rabatt ohne Gegenleistung"
    assert rows["call-c"]["reason"]["event_id"] == "disc-1"


def test_downgrade_reason_carries_item_id_and_counter_evidence():
    rows = {r["call_id"]: r for r in rank_triage_candidates(_corpus())}
    reason_e = rows["call-e"]["reason"]
    assert reason_e["label"] == "2 vom Kritiker herabgestufte Bewertungen"
    assert reason_e["item_id"] == "disc_budget"
    assert reason_e["event_id"] == "claim-3"
    assert rows["call-e"]["downgrade_count"] == 2


def test_null_percentile_falls_back_to_raw_score_band():
    rows = {r["call_id"]: r for r in rank_triage_candidates(_corpus())}
    row_d = rows["call-d"]
    assert row_d["percentile"] is None
    assert row_d["score"] == 25
    assert row_d["reason"] == {"label": "Score unter 30 von 100", "event_id": None}


def test_clean_call_ranks_last_with_no_reason():
    rows = rank_triage_candidates(_corpus())
    last = rows[-1]
    assert last["call_id"] == "call-f"
    assert last["reason"] is None
    assert last["downgrade_count"] == 0


def test_component_weights_applied():
    components = triage_components(
        _timeline(
            _objection("obj-1", resolved=False),
            _buying_signal("bs-1", rep_response="missed"),
            _discount("disc-1", conditioned=False),
        ),
        _critic_deltas(3),
        overall_score=40,
        percentile=0.1,
    )
    by_key = {c["key"]: c["contribution"] for c in components}
    assert by_key["unresolved_objections"] == WEIGHT_UNRESOLVED_OBJECTION
    assert by_key["missed_buying_signals"] == WEIGHT_MISSED_BUYING_SIGNAL
    assert by_key["unconditioned_discounts"] == WEIGHT_UNCONDITIONED_DISCOUNT
    assert by_key["critic_downgrades"] == 3 * WEIGHT_CRITIC_DOWNGRADE
    assert by_key["score_band"] == 2.0  # bottom quartile


# ---------------------------------------------------------------------------
# Score-context (D3)
# ---------------------------------------------------------------------------


def test_score_context_eval_corpus_below_threshold():
    ctx = build_score_context(30, team_scores=[50, 60])
    assert ctx["source"] == "eval_corpus"
    assert ctx["n"] == len(EVAL_CORPUS_SCORES)
    assert ctx["calibrating"] is True
    assert str(len(EVAL_CORPUS_SCORES)) in ctx["calibrating_message"]
    # 5 of the 9 eval scores (4, 10, 22, 22, 28) sit strictly below 30.
    assert ctx["percentile"] == round(5 / 9, 3)
    assert ctx["percentile_label"] == "above average"


def test_score_context_bins_are_ten_fixed_decades():
    ctx = build_score_context(50, team_scores=[])
    assert len(ctx["bins"]) == 10
    assert ctx["bins"][0] == {"lo": 0, "hi": 10, "count": 1}  # score 4
    assert sum(b["count"] for b in ctx["bins"]) == len(EVAL_CORPUS_SCORES)


def test_score_context_switches_to_team_corpus_at_threshold():
    team = [i % 101 for i in range(50)]
    ctx = build_score_context(50, team_scores=team)
    assert ctx["source"] == "team_corpus"
    assert ctx["n"] == 50
    assert ctx["calibrating"] is False
    assert ctx["calibrating_message"] is None
    assert sum(b["count"] for b in ctx["bins"]) == 50


def test_score_context_score_100_lands_in_last_bin():
    team = [100] * 50
    ctx = build_score_context(100, team_scores=team)
    assert ctx["bins"][-1] == {"lo": 90, "hi": 100, "count": 50}
    assert ctx["percentile"] == 0.0  # nothing strictly below 100


def test_score_context_null_score_yields_null_percentile():
    ctx = build_score_context(None, team_scores=[])
    assert ctx["percentile"] is None
    assert ctx["percentile_label"] is None
    assert ctx["source"] == "eval_corpus"


def test_select_reference_never_blends():
    ref, source = select_reference([55] * 49)
    assert source == "eval_corpus"
    assert ref == list(EVAL_CORPUS_SCORES)
    ref, source = select_reference([55] * 50)
    assert source == "team_corpus"
    assert ref == [55] * 50
