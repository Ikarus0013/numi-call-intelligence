"""Deterministic scorer math for the NUM-1443 Doer eval (stdlib-only, no DB)."""

from __future__ import annotations

from evals.doer import scoring


def test_title_overlap_ignores_stopwords_and_surface_order():
    # Same content, different word order + function words -> full gold coverage.
    assert scoring.title_overlap(
        "Send the pricing deck to Ruben", "Send Ruben the pricing deck"
    ) == 1.0
    assert scoring.title_overlap("unrelated chit chat", "send the deck") == 0.0


def test_score_meeting_counts_tp_fp_fn():
    predicted = {
        "action_items": [
            {"title": "Send Ruben the pricing deck", "owner_speaker": "Speaker 2"},
            {"title": "Book the venue for the offsite", "owner_speaker": "Speaker 1"},
            {"title": "Totally hallucinated task", "owner_speaker": "Speaker 3"},
        ],
        "decisions": [{"title": "Ship the pilot in September"}],
    }
    gold = {
        "action_items": [
            {"title": "Send the pricing deck to Ruben", "owner_speaker": "Speaker 2"},
            {"title": "Book a venue for the offsite", "owner_speaker": "Speaker 2"},
            {"title": "Prepare the Q3 forecast", "owner_speaker": "Speaker 1"},
        ],
        "decisions": [{"title": "Ship the pilot to Zaandata in September"}],
    }
    s = scoring.score_meeting(predicted, gold)
    assert s["action_tp"] == 2  # deck + venue
    assert s["action_fp"] == 1  # hallucinated
    assert s["action_fn"] == 1  # forecast missed
    assert s["decision_tp"] == 1
    assert s["decision_fp"] == 0
    # owner: 2 matched with gold owners; deck owner correct (Speaker 2),
    # venue owner wrong (pred Speaker 1 vs gold Speaker 2).
    assert s["owner_total"] == 2
    assert s["owner_correct"] == 1


def test_aggregate_and_gate_pass():
    per_meeting = [
        {"action_tp": 8, "action_fp": 1, "action_fn": 2,
         "decision_tp": 3, "decision_fp": 1, "decision_fn": 0,
         "owner_total": 6, "owner_correct": 5},
    ]
    m = scoring.aggregate(per_meeting)
    assert round(m["action_item_precision"], 3) == round(8 / 9, 3)  # 0.889 >= 0.80
    assert round(m["action_item_recall"], 3) == 0.8  # >= 0.70
    assert round(m["decision_precision"], 3) == 0.75  # >= 0.75
    assert scoring.gate_failures(m) == []


def test_gate_fails_below_bar_and_on_null():
    below = {
        "action_item_precision": 0.5,
        "action_item_recall": 0.9,
        "decision_precision": 0.9,
    }
    fails = scoring.gate_failures(below)
    assert any("action_item_precision" in f for f in fails)

    # A 0/0 denominator -> None -> null fails closed.
    null_metrics = scoring.aggregate(
        [{"action_tp": 0, "action_fp": 0, "action_fn": 0,
          "decision_tp": 0, "decision_fp": 0, "decision_fn": 0,
          "owner_total": 0, "owner_correct": 0}]
    )
    assert scoring.gate_failures(null_metrics)  # non-empty: no data is not green


def test_missing_run_records_fails():
    assert scoring.gate_failures(scoring.aggregate([]))
