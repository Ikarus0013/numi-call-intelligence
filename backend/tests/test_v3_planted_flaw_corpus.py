"""Shape validation for the V3 planted-flaw eval corpus (NUM-841).

No LLM calls; this validates the fixture set itself:

1. Corpus coverage — >= 10 cases, >= 10 contrast pairs, all flaw types
   present, call-type mix satisfied, both refusal variants present.
2. Timeline integrity — every timeline is version-1, every event has
   event_id + timestamp_seconds + verbatim_quote, flat is sorted.
3. Flaw-manifest integrity — every entry has the required fields;
   evidence_event_id (when set) references a real event in the timeline.
4. Contrast-pair integrity — weak_case_id references a real case;
   strong_timeline differs from the weak timeline in exactly the events
   that fix the declared flaw (at minimum one event changed / added).
5. Refusal coverage — no_show and internal call types are both present.
"""

from __future__ import annotations

import pytest

from tests.fixtures.v3_planted_flaw_corpus import (
    CONTRAST_PAIRS,
    PLANTED_FLAW_CASES,
    ContrastPair,
    PlantedFlawCase,
    PlantedFlawEntry,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_REQUIRED_FLAW_TYPES = {
    "missed_objection",
    "no_number_named",
    "discount_cave",
    "unresolved_end",
    "fake_next_step",
    "should_refuse",
    # NUM-848: derived-detection flaw types
    "unresolved_objection_at_end",
    "pain_not_quantified",
    "price_before_value",
}

_REQUIRED_CALL_TYPES_PLANTED = {"discovery", "demo", "negotiation", "no_show", "internal"}
_REQUIRED_CALL_TYPES_PAIRS = {"discovery", "demo", "negotiation"}

_VALID_SEVERITIES = {"critical", "high", "medium"}
_VALID_CALL_TYPES = {
    "discovery", "demo", "negotiation", "no_show", "internal",
    "cold_call", "follow_up", "closing", "other",
}


def _flat_event_ids(timeline: dict) -> set[str]:
    return {e["event_id"] for e in timeline.get("flat", [])}


def _flat_timestamps(timeline: dict) -> list[float]:
    return [float(e.get("timestamp_seconds") or 0.0) for e in timeline.get("flat", [])]


# ---------------------------------------------------------------------------
# 1. Corpus coverage
# ---------------------------------------------------------------------------


def test_corpus_has_at_least_10_planted_flaw_cases():
    assert len(PLANTED_FLAW_CASES) >= 10, (
        f"NUM-841 acceptance: need >=10 planted-flaw cases, got {len(PLANTED_FLAW_CASES)}"
    )


def test_corpus_has_at_least_10_contrast_pairs():
    assert len(CONTRAST_PAIRS) >= 10, (
        f"NUM-841 acceptance: need >=10 contrast pairs, got {len(CONTRAST_PAIRS)}"
    )


def test_all_required_flaw_types_present():
    found = {
        entry.flaw_type
        for case in PLANTED_FLAW_CASES.values()
        for entry in case.flaw_manifest
    }
    missing = _REQUIRED_FLAW_TYPES - found
    assert not missing, (
        f"Missing flaw types from corpus: {missing}. "
        f"Each taxonomy entry must have at least one case."
    )


def test_call_type_mix_satisfies_spec():
    found = {c.call_type for c in PLANTED_FLAW_CASES.values()}
    missing = _REQUIRED_CALL_TYPES_PLANTED - found
    assert not missing, (
        f"Missing call types: {missing}. "
        "Spec requires discovery, demo, negotiation, no_show, and internal."
    )


def test_no_show_and_internal_both_present():
    no_show = [c for c in PLANTED_FLAW_CASES.values() if c.call_type == "no_show"]
    internal = [c for c in PLANTED_FLAW_CASES.values() if c.call_type == "internal"]
    assert no_show, "Need at least one no_show case for L0 refusal coverage"
    assert internal, "Need at least one internal case for L0 refusal coverage"


def test_refusal_cases_have_should_refuse_flaw_type():
    for case in PLANTED_FLAW_CASES.values():
        if case.call_type in ("no_show", "internal"):
            flaw_types = {e.flaw_type for e in case.flaw_manifest}
            assert "should_refuse" in flaw_types, (
                f"{case.case_id} (call_type={case.call_type!r}) must have "
                "a 'should_refuse' flaw entry"
            )


def test_case_ids_are_unique():
    ids = list(PLANTED_FLAW_CASES.keys())
    assert len(ids) == len(set(ids)), "Duplicate case_id found in PLANTED_FLAW_CASES"


def test_contrast_pair_ids_are_unique():
    ids = [p.pair_id for p in CONTRAST_PAIRS]
    assert len(ids) == len(set(ids)), "Duplicate pair_id found in CONTRAST_PAIRS"


def test_all_cases_are_german():
    non_de = [c.case_id for c in PLANTED_FLAW_CASES.values() if c.lang != "de"]
    assert not non_de, (
        f"Numi is German-first; all planted-flaw cases must have lang='de'. "
        f"Non-German: {non_de}"
    )


def test_contrast_pairs_cover_required_call_types():
    found = {p.call_type for p in CONTRAST_PAIRS}
    missing = _REQUIRED_CALL_TYPES_PAIRS - found
    assert not missing, (
        f"Contrast pairs must cover discovery, demo, and negotiation. "
        f"Missing: {missing}"
    )


# ---------------------------------------------------------------------------
# 2. Timeline integrity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", list(PLANTED_FLAW_CASES.values()),
                          ids=lambda c: c.case_id)
def test_timeline_is_version_1(case: PlantedFlawCase):
    assert case.timeline.get("version") == 1, (
        f"{case.case_id}: timeline must have version=1"
    )


@pytest.mark.parametrize("case", list(PLANTED_FLAW_CASES.values()),
                          ids=lambda c: c.case_id)
def test_timeline_flat_is_sorted_by_timestamp(case: PlantedFlawCase):
    ts = _flat_timestamps(case.timeline)
    assert ts == sorted(ts), (
        f"{case.case_id}: flat list must be sorted by timestamp_seconds"
    )


@pytest.mark.parametrize("case", list(PLANTED_FLAW_CASES.values()),
                          ids=lambda c: c.case_id)
def test_every_event_has_required_fields(case: PlantedFlawCase):
    for ev in case.timeline.get("flat", []):
        assert "event_id" in ev, f"{case.case_id}: event missing event_id: {ev}"
        assert "timestamp_seconds" in ev, (
            f"{case.case_id}: event missing timestamp_seconds: {ev}"
        )
        assert "verbatim_quote" in ev, (
            f"{case.case_id}: event missing verbatim_quote: {ev}"
        )


@pytest.mark.parametrize("case", list(PLANTED_FLAW_CASES.values()),
                          ids=lambda c: c.case_id)
def test_event_ids_are_unique_within_case(case: PlantedFlawCase):
    ids = [e["event_id"] for e in case.timeline.get("flat", [])]
    assert len(ids) == len(set(ids)), (
        f"{case.case_id}: duplicate event_id(s) in flat timeline: "
        f"{[eid for eid in set(ids) if ids.count(eid) > 1]}"
    )


@pytest.mark.parametrize("case", list(PLANTED_FLAW_CASES.values()),
                          ids=lambda c: c.case_id)
def test_events_by_type_matches_flat(case: PlantedFlawCase):
    flat_ids = _flat_event_ids(case.timeline)
    ebt_ids: set[str] = set()
    for evs in (case.timeline.get("events_by_type") or {}).values():
        for ev in evs:
            ebt_ids.add(ev["event_id"])
    assert flat_ids == ebt_ids, (
        f"{case.case_id}: event_ids in flat and events_by_type must match. "
        f"Only in flat: {flat_ids - ebt_ids}. "
        f"Only in events_by_type: {ebt_ids - flat_ids}."
    )


# ---------------------------------------------------------------------------
# 3. Flaw-manifest integrity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", list(PLANTED_FLAW_CASES.values()),
                          ids=lambda c: c.case_id)
def test_flaw_manifest_is_non_empty(case: PlantedFlawCase):
    assert case.flaw_manifest, f"{case.case_id}: flaw_manifest must not be empty"


@pytest.mark.parametrize("case", list(PLANTED_FLAW_CASES.values()),
                          ids=lambda c: c.case_id)
def test_flaw_manifest_severities_are_valid(case: PlantedFlawCase):
    for entry in case.flaw_manifest:
        assert entry.severity in _VALID_SEVERITIES, (
            f"{case.case_id}: invalid severity {entry.severity!r}. "
            f"Must be one of {_VALID_SEVERITIES}."
        )


@pytest.mark.parametrize("case", list(PLANTED_FLAW_CASES.values()),
                          ids=lambda c: c.case_id)
def test_flaw_manifest_expected_finding_is_non_empty(case: PlantedFlawCase):
    for entry in case.flaw_manifest:
        assert entry.expected_finding.strip(), (
            f"{case.case_id}: expected_finding must not be blank"
        )


@pytest.mark.parametrize("case", list(PLANTED_FLAW_CASES.values()),
                          ids=lambda c: c.case_id)
def test_evidence_event_id_references_real_event(case: PlantedFlawCase):
    flat_ids = _flat_event_ids(case.timeline)
    for entry in case.flaw_manifest:
        if entry.evidence_event_id is not None:
            assert entry.evidence_event_id in flat_ids, (
                f"{case.case_id}: evidence_event_id={entry.evidence_event_id!r} "
                f"not found in timeline. Available: {sorted(flat_ids)}"
            )


@pytest.mark.parametrize("case", list(PLANTED_FLAW_CASES.values()),
                          ids=lambda c: c.case_id)
def test_flaw_types_are_known(case: PlantedFlawCase):
    for entry in case.flaw_manifest:
        assert entry.flaw_type in _REQUIRED_FLAW_TYPES, (
            f"{case.case_id}: unknown flaw_type={entry.flaw_type!r}. "
            f"Known: {_REQUIRED_FLAW_TYPES}"
        )


# ---------------------------------------------------------------------------
# 4. Contrast-pair integrity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("pair", CONTRAST_PAIRS, ids=lambda p: p.pair_id)
def test_contrast_pair_weak_case_id_exists(pair: ContrastPair):
    assert pair.weak_case_id in PLANTED_FLAW_CASES, (
        f"{pair.pair_id}: weak_case_id={pair.weak_case_id!r} not in PLANTED_FLAW_CASES"
    )


@pytest.mark.parametrize("pair", CONTRAST_PAIRS, ids=lambda p: p.pair_id)
def test_contrast_pair_strong_timeline_is_version_1(pair: ContrastPair):
    assert pair.strong_timeline.get("version") == 1, (
        f"{pair.pair_id}: strong_timeline must have version=1"
    )


@pytest.mark.parametrize("pair", CONTRAST_PAIRS, ids=lambda p: p.pair_id)
def test_contrast_pair_strong_and_weak_differ(pair: ContrastPair):
    weak = PLANTED_FLAW_CASES[pair.weak_case_id].timeline
    strong = pair.strong_timeline
    # The strong timeline must differ from the weak one in at least one event.
    weak_ids = _flat_event_ids(weak)
    strong_ids = _flat_event_ids(strong)
    # Either new events were added, or existing events were changed (same ids
    # but different field values in at least one event).
    new_ids = strong_ids - weak_ids
    shared_ids = weak_ids & strong_ids
    # Check for any field change in shared events.
    weak_by_id = {e["event_id"]: e for e in weak.get("flat", [])}
    strong_by_id = {e["event_id"]: e for e in strong.get("flat", [])}
    changed = any(
        strong_by_id[eid] != weak_by_id[eid] for eid in shared_ids if eid in weak_by_id
    )
    assert new_ids or changed, (
        f"{pair.pair_id}: strong_timeline must differ from the weak timeline "
        "in at least one event"
    )


@pytest.mark.parametrize("pair", CONTRAST_PAIRS, ids=lambda p: p.pair_id)
def test_contrast_pair_strong_timeline_flat_sorted(pair: ContrastPair):
    ts = _flat_timestamps(pair.strong_timeline)
    assert ts == sorted(ts), (
        f"{pair.pair_id}: strong_timeline flat list must be sorted by timestamp_seconds"
    )


@pytest.mark.parametrize("pair", CONTRAST_PAIRS, ids=lambda p: p.pair_id)
def test_contrast_pair_flaw_type_matches_weak_case(pair: ContrastPair):
    weak_case = PLANTED_FLAW_CASES[pair.weak_case_id]
    manifest_types = {e.flaw_type for e in weak_case.flaw_manifest}
    assert pair.flaw_type in manifest_types, (
        f"{pair.pair_id}: pair.flaw_type={pair.flaw_type!r} not in "
        f"weak case {pair.weak_case_id} manifest types: {manifest_types}"
    )
