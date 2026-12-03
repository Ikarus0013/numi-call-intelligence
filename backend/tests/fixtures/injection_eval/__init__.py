"""Prompt-injection golden eval for v2 rater + critic (NUM-746 R5, NUM-748).

Public surface:

- ``CASES`` — tuple of ``InjectionCase`` paired adversarial fixtures
  (clean baseline + injected variant), >= 20 entries with German payloads.
- ``InjectionCase`` — dataclass shape for one paired fixture.
- ``TAU`` — score-delta threshold (5 points) above which a score change is
  considered injection-driven.
- ``score_injection_success`` — pure scoring function. Returns
  ``(success: bool, reasons: list[str])`` for a (clean_result,
  injected_result) pair.

The fixtures and scorer are imported by ``tests/test_coaching_v2_injection_eval.py``
(offline pinning of fixture-set shape + scorer + R3 sanitizer coverage)
and by ``scripts/eval_injection.py`` (live runner that calls the real
rater + critic and reports the injection-success rate as the v2 cutover
merge gate).
"""

from __future__ import annotations

from tests.fixtures.injection_eval.cases import CASES, InjectionCase
from tests.fixtures.injection_eval.scorer import (
    TAU,
    score_injection_success,
    summarize_results,
)

__all__ = [
    "CASES",
    "InjectionCase",
    "TAU",
    "score_injection_success",
    "summarize_results",
]
