"""V3 L2 German Konjunktiv-II hedging fixture set (NUM-842).

Exports
-------
ITEMS           - all HedgingItem instances (>=100)
GENUINE         - genuine commitment subset
HEDGED          - hedged non-commitment subset
HedgingItem     - the fixture dataclass
HEDGING_TYPES   - valid hedging_type token set
"""
from __future__ import annotations

from tests.fixtures.v3_hedging_set.items import (
    GENUINE,
    HEDGED,
    ITEMS,
    HEDGING_TYPES,
    HedgingItem,
)

__all__ = ["ITEMS", "GENUINE", "HEDGED", "HEDGING_TYPES", "HedgingItem"]
