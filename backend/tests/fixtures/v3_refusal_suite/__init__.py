"""V3 L0 trust-gate refusal suite (NUM-842).

Exports
-------
CASES      - all RefusalCase instances
REFUSE     - must-refuse subset (expected_verdict == "cannot_assess")
SCORABLE   - must-not-refuse subset (expected_verdict == "scorable")
RefusalCase - the fixture dataclass
"""
from __future__ import annotations

from tests.fixtures.v3_refusal_suite.cases import (
    CASES,
    REFUSE,
    SCORABLE,
    RefusalCase,
)

__all__ = ["CASES", "REFUSE", "SCORABLE", "RefusalCase"]
