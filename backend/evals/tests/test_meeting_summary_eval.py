"""Offline tests for the meeting-summary eval harness (NUM-1064).

No LLM, no API key: pins the fixture loader, the per-language aggregation, and
the NUM-1062 parity gate so the gate logic can't silently drift.
"""

from __future__ import annotations

from evals import meeting_summary_eval as ev


def test_example_fixture_excluded_from_corpus():
    # _example.json has is_corpus=false and must never be scored.
    fixtures = ev.load_fixtures()
    assert all(f.is_corpus for f in fixtures)
    assert all(f.fixture_id != "_example-nl-shape-reference" for f in fixtures)


def _row(f, e, a, l):
    return {
        "faithfulness": {"score": f, "rationale": ""},
        "extraction": {"score": e, "rationale": ""},
        "attribution": {"score": a, "rationale": ""},
        "language_quality": {"score": l, "rationale": ""},
    }


def test_aggregate_means_per_language():
    scores = {"nl": [_row(1.0, 0.8, 0.6, 1.0), _row(0.8, 0.6, 0.8, 0.8)]}
    agg = ev.aggregate(scores)
    assert agg["nl"]["faithfulness"] == 0.9
    assert agg["nl"]["extraction"] == 0.7


def test_gate_passes_above_floor():
    agg = {"nl": {"faithfulness": 0.85, "extraction": 0.75, "attribution": 0.65, "language_quality": 0.85}}
    passed, failures = ev.gate(agg)
    assert passed
    assert failures == []


def test_gate_fails_below_floor():
    agg = {"nl": {"faithfulness": 0.6, "extraction": 0.75, "attribution": 0.65, "language_quality": 0.85}}
    passed, failures = ev.gate(agg)
    assert not passed
    assert any("faithfulness" in f for f in failures)


def test_gate_fails_when_gate_language_absent():
    agg = {"de": {"faithfulness": 1.0, "extraction": 1.0, "attribution": 1.0, "language_quality": 1.0}}
    passed, failures = ev.gate(agg)
    assert not passed
