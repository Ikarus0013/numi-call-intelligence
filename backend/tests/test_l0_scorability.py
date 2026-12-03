"""L0 trust-gate tests: check_scorability against all refusal-suite fixtures (NUM-845).

All tests are offline (no DB, no LLM). They verify that:
  - The gate constants match the fixture pins (so fixture and gate agree).
  - Every fixture case produces the correct (verdict, reason) tuple.
"""

from __future__ import annotations

import pytest

from app.services.scorability import (
    ASR_CONFIDENCE_FLOOR,
    MIN_CALL_SECONDS,
    MIN_PROSPECT_SECONDS,
    SUPPORTED_LANGUAGES,
    check_scorability,
)
from tests.fixtures.v3_refusal_suite import CASES, RefusalCase
from tests.fixtures.v3_refusal_suite.cases import (
    ASR_CONFIDENCE_FLOOR as FIXTURE_ASR_FLOOR,
    MIN_CALL_SECONDS as FIXTURE_MIN_CALL,
    MIN_PROSPECT_SECONDS as FIXTURE_MIN_PROSPECT,
    SUPPORTED_LANGUAGES as FIXTURE_SUPPORTED,
)


def test_scorability_constants_match_fixtures():
    """Gate constants must be identical to the eval-fixture pins."""
    assert ASR_CONFIDENCE_FLOOR == FIXTURE_ASR_FLOOR
    assert MIN_CALL_SECONDS == FIXTURE_MIN_CALL
    assert MIN_PROSPECT_SECONDS == FIXTURE_MIN_PROSPECT
    assert SUPPORTED_LANGUAGES == FIXTURE_SUPPORTED


@pytest.mark.parametrize("case", CASES, ids=[c.case_id for c in CASES])
def test_l0_gate_matches_fixture_verdict(case: RefusalCase) -> None:
    verdict, reason = check_scorability(case.call_metadata)
    assert verdict == case.expected_verdict, (
        f"{case.case_id}: expected verdict={case.expected_verdict!r}, got {verdict!r}"
    )
    assert reason == case.expected_reason, (
        f"{case.case_id}: expected reason={case.expected_reason!r}, got {reason!r}"
    )


def test_low_asr_confidence_fixtures_are_refused():
    """RF_low_asr_de_01 and RF_low_asr_de_02 must both return low_asr_confidence."""
    low_asr_cases = [c for c in CASES if c.case_id.startswith("RF_low_asr")]
    assert len(low_asr_cases) >= 2, "expected at least 2 low_asr fixture cases"
    for case in low_asr_cases:
        verdict, reason = check_scorability(case.call_metadata)
        assert verdict == "cannot_assess", f"{case.case_id}: should be refused"
        assert reason == "low_asr_confidence", f"{case.case_id}: wrong reason {reason!r}"
