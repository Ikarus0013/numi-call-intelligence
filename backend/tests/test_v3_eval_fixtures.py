"""V3 eval fixture validation (NUM-842).

Validates that both fixture sets satisfy the NUM-842 Done-when criteria:

1. **Refusal suite** — covers both directions (must-refuse and must-not-refuse)
   with expected outputs and correct L0 metadata shapes.
2. **Konjunktiv hedging set** — 100+ labeled items including Modalpartikel
   and separable-verb cases; valid label/type taxonomy; buying-signal weights
   in range.

All tests are offline (no LLM call). They pin the fixture format so the P1
build can import these directly without adaptation.
"""

from __future__ import annotations

import pytest

from tests.fixtures.v3_hedging_set import (
    GENUINE,
    HEDGED,
    HEDGING_TYPES,
    ITEMS as HEDGING_ITEMS,
    HedgingItem,
)
from tests.fixtures.v3_refusal_suite import (
    CASES as REFUSAL_CASES,
    REFUSE,
    SCORABLE,
    RefusalCase,
)
from tests.fixtures.v3_refusal_suite.cases import (
    ASR_CONFIDENCE_FLOOR,
    MIN_CALL_SECONDS,
    MIN_PROSPECT_SECONDS,
    SUPPORTED_LANGUAGES,
)


# ---------------------------------------------------------------------------
# Refusal suite — shape
# ---------------------------------------------------------------------------


def test_refusal_suite_has_both_directions():
    assert REFUSE, "Refusal suite must contain at least one must-refuse case"
    assert SCORABLE, "Refusal suite must contain at least one must-not-refuse case"


def test_refusal_suite_verdict_values():
    for c in REFUSAL_CASES:
        assert c.expected_verdict in ("cannot_assess", "scorable"), (
            f"{c.case_id}: expected_verdict must be 'cannot_assess' or 'scorable', "
            f"got {c.expected_verdict!r}"
        )


def test_refusal_suite_cannot_assess_cases_have_reason():
    for c in REFUSE:
        assert c.expected_reason is not None, (
            f"{c.case_id}: cannot_assess case must declare expected_reason"
        )


def test_refusal_suite_scorable_cases_have_no_reason():
    for c in SCORABLE:
        assert c.expected_reason is None, (
            f"{c.case_id}: scorable case must NOT declare expected_reason"
        )


def test_refusal_suite_case_ids_are_unique():
    ids = [c.case_id for c in REFUSAL_CASES]
    assert len(ids) == len(set(ids)), "duplicate case_id in refusal suite"


def test_refusal_suite_known_reason_tokens():
    valid_reasons = {
        "no_show",
        "internal_call",
        "low_asr_confidence",
        "wrong_language",
        "call_too_short",
        "voicemail",
    }
    for c in REFUSE:
        assert c.expected_reason in valid_reasons, (
            f"{c.case_id}: unknown refusal reason {c.expected_reason!r}; "
            f"valid: {valid_reasons}"
        )


def test_refusal_suite_covers_all_refusal_reasons():
    covered = {c.expected_reason for c in REFUSE}
    required = {
        "no_show",
        "internal_call",
        "low_asr_confidence",
        "wrong_language",
        "call_too_short",
        "voicemail",
    }
    missing = required - covered
    assert not missing, (
        f"NUM-842: refusal suite must cover all L0 refusal reasons; "
        f"missing: {missing}"
    )


def test_refusal_suite_metadata_has_required_fields():
    required = {
        "call_type",
        "duration_seconds",
        "language_detected",
        "asr_mean_confidence",
        "asr_min_confidence",
        "prospect_talk_seconds",
        "speaker_count",
        "all_speakers_same_company",
    }
    for c in REFUSAL_CASES:
        missing = required - set(c.call_metadata)
        assert not missing, (
            f"{c.case_id}: call_metadata missing fields: {missing}"
        )


def test_refusal_suite_segments_have_required_fields():
    required = {"t_start_ms", "t_end_ms", "speaker", "text", "asr_confidence"}
    for c in REFUSAL_CASES:
        for seg in c.segments:
            missing = required - set(seg)
            assert not missing, (
                f"{c.case_id}: segment missing fields {missing}: {seg!r}"
            )


# ---------------------------------------------------------------------------
# Refusal suite — L0 threshold consistency
# ---------------------------------------------------------------------------


def test_no_show_cases_have_low_prospect_talk():
    """no_show cases must have prospect_talk_seconds < MIN_PROSPECT_SECONDS."""
    for c in REFUSE:
        if c.expected_reason == "no_show":
            pt = c.call_metadata["prospect_talk_seconds"]
            assert pt < MIN_PROSPECT_SECONDS, (
                f"{c.case_id}: no_show case has prospect_talk_seconds={pt} "
                f">= threshold {MIN_PROSPECT_SECONDS}"
            )


def test_call_too_short_cases_are_below_min_duration():
    """call_too_short cases must have duration_seconds < MIN_CALL_SECONDS."""
    for c in REFUSE:
        if c.expected_reason == "call_too_short":
            dur = c.call_metadata["duration_seconds"]
            assert dur < MIN_CALL_SECONDS, (
                f"{c.case_id}: call_too_short case has duration={dur}s "
                f">= threshold {MIN_CALL_SECONDS}s"
            )


def test_low_asr_confidence_cases_are_below_floor():
    """low_asr_confidence cases must have asr_mean_confidence < ASR_CONFIDENCE_FLOOR."""
    for c in REFUSE:
        if c.expected_reason == "low_asr_confidence":
            conf = c.call_metadata["asr_mean_confidence"]
            assert conf < ASR_CONFIDENCE_FLOOR, (
                f"{c.case_id}: low_asr_confidence case has mean_confidence={conf} "
                f">= floor {ASR_CONFIDENCE_FLOOR}"
            )


def test_wrong_language_cases_have_unsupported_language():
    """wrong_language cases must use a language outside SUPPORTED_LANGUAGES."""
    for c in REFUSE:
        if c.expected_reason == "wrong_language":
            lang = c.call_metadata["language_detected"]
            assert lang not in SUPPORTED_LANGUAGES, (
                f"{c.case_id}: wrong_language case has language_detected={lang!r} "
                f"which IS in SUPPORTED_LANGUAGES={SUPPORTED_LANGUAGES}"
            )


def test_internal_call_cases_have_same_company_flag():
    """internal_call cases must set all_speakers_same_company=True."""
    for c in REFUSE:
        if c.expected_reason == "internal_call":
            flag = c.call_metadata["all_speakers_same_company"]
            assert flag is True, (
                f"{c.case_id}: internal_call case must have "
                "all_speakers_same_company=True"
            )


def test_scorable_cases_pass_all_thresholds():
    """Scorable cases must satisfy every L0 threshold they're tested against."""
    for c in SCORABLE:
        meta = c.call_metadata
        lang = meta["language_detected"]
        dur = meta["duration_seconds"]
        conf = meta["asr_mean_confidence"]
        pt = meta["prospect_talk_seconds"]
        same_co = meta["all_speakers_same_company"]

        assert lang in SUPPORTED_LANGUAGES, (
            f"{c.case_id}: scorable case has unsupported language {lang!r}"
        )
        assert dur >= MIN_CALL_SECONDS, (
            f"{c.case_id}: scorable case has duration={dur}s < threshold"
        )
        assert conf >= ASR_CONFIDENCE_FLOOR, (
            f"{c.case_id}: scorable case has asr_mean_confidence={conf} < floor"
        )
        assert pt >= MIN_PROSPECT_SECONDS, (
            f"{c.case_id}: scorable case has prospect_talk_seconds={pt} < threshold"
        )
        assert same_co is False, (
            f"{c.case_id}: scorable case has all_speakers_same_company=True"
        )


# ---------------------------------------------------------------------------
# Hedging set — shape
# ---------------------------------------------------------------------------


def test_hedging_set_has_at_least_100_items():
    assert len(HEDGING_ITEMS) >= 100, (
        f"NUM-842 acceptance: hedging set needs >=100 items, got {len(HEDGING_ITEMS)}"
    )


def test_hedging_set_item_ids_are_unique():
    ids = [i.item_id for i in HEDGING_ITEMS]
    assert len(ids) == len(set(ids)), "duplicate item_id in hedging set"


def test_hedging_set_labels_are_valid():
    valid = {"genuine_commitment", "hedged_noncommitment"}
    for item in HEDGING_ITEMS:
        assert item.label in valid, (
            f"{item.item_id}: unknown label {item.label!r}; valid: {valid}"
        )


def test_hedging_set_hedging_types_are_valid():
    for item in HEDGING_ITEMS:
        assert item.hedging_type in HEDGING_TYPES, (
            f"{item.item_id}: unknown hedging_type {item.hedging_type!r}; "
            f"valid: {HEDGING_TYPES}"
        )


def test_hedging_set_buying_signal_weights_in_range():
    for item in HEDGING_ITEMS:
        w = item.buying_signal_weight
        assert 0.0 <= w <= 1.0, (
            f"{item.item_id}: buying_signal_weight={w} out of [0,1]"
        )


def test_hedging_set_speakers_are_valid():
    valid = {"prospect", "rep"}
    for item in HEDGING_ITEMS:
        assert item.speaker in valid, (
            f"{item.item_id}: unknown speaker {item.speaker!r}; valid: {valid}"
        )


def test_hedging_set_texts_are_non_empty():
    for item in HEDGING_ITEMS:
        assert item.text.strip(), f"{item.item_id}: text must not be empty"


def test_hedging_set_explanations_are_non_empty():
    for item in HEDGING_ITEMS:
        assert item.explanation.strip(), (
            f"{item.item_id}: explanation must not be empty"
        )


# ---------------------------------------------------------------------------
# Hedging set — coverage
# ---------------------------------------------------------------------------


def test_hedging_set_has_modalpartikel_cases():
    mp = [i for i in HEDGING_ITEMS if i.hedging_type == "modalpartikel"]
    assert len(mp) >= 10, (
        f"NUM-842: hedging set must include Modalpartikel cases; got {len(mp)}"
    )


def test_hedging_set_has_separable_verb_cases():
    sv = [i for i in HEDGING_ITEMS if i.hedging_type == "separable_verb"]
    assert len(sv) >= 10, (
        f"NUM-842: hedging set must include separable-verb cases; got {len(sv)}"
    )


def test_hedging_set_has_konjunktiv_ii_cases():
    k2 = [i for i in HEDGING_ITEMS if i.hedging_type == "konjunktiv_ii"]
    assert len(k2) >= 20, (
        f"NUM-842: hedging set must include Konjunktiv-II cases; got {len(k2)}"
    )


def test_hedging_set_covers_both_directions():
    assert GENUINE, "Hedging set must have genuine_commitment items"
    assert HEDGED, "Hedging set must have hedged_noncommitment items"


def test_hedging_set_has_false_positive_cases():
    fp = [i for i in HEDGING_ITEMS if i.hedging_type == "false_positive"]
    assert fp, (
        "NUM-842: hedging set must include false_positive cases (polite Konjunktiv "
        "that is genuine); the P1 detector must not downgrade these"
    )


def test_hedging_set_has_double_hedge_cases():
    dh = [i for i in HEDGING_ITEMS if i.hedging_type == "double_hedge"]
    assert len(dh) >= 5, (
        f"NUM-842: hedging set must include double-hedge cases; got {len(dh)}"
    )


def test_hedging_set_genuine_items_have_high_weights():
    """Genuine commitment items should not have buying_signal_weight == 0."""
    zero_weight_genuine = [
        i for i in GENUINE if i.buying_signal_weight == 0.0
    ]
    assert not zero_weight_genuine, (
        f"genuine_commitment items must not have buying_signal_weight=0.0: "
        f"{[i.item_id for i in zero_weight_genuine]}"
    )


def test_hedging_set_hedged_items_have_low_weights():
    """Hedged items that are pure stalls (not conditional/false-positive) should
    not have buying_signal_weight >= 1.0."""
    full_weight_hedged = [
        i for i in HEDGED if i.buying_signal_weight >= 1.0
    ]
    assert not full_weight_hedged, (
        f"hedged_noncommitment items must not have buying_signal_weight=1.0: "
        f"{[i.item_id for i in full_weight_hedged]}"
    )
