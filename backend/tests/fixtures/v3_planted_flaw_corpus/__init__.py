"""V3 planted-flaw eval corpus (NUM-841).

Exports
-------
PLANTED_FLAW_CASES  dict[str, PlantedFlawCase]  — keyed by case_id
CONTRAST_PAIRS      tuple[ContrastPair, ...]
PlantedFlawCase     — transcript + flaw_manifest dataclass
PlantedFlawEntry    — one flaw entry in the manifest
ContrastPair        — (weak, strong) separation-test pair
"""
from __future__ import annotations

from tests.fixtures.v3_planted_flaw_corpus.cases import (
    CONTRAST_PAIRS,
    PLANTED_FLAW_CASES,
    ContrastPair,
    PlantedFlawCase,
    PlantedFlawEntry,
)

__all__ = [
    "PLANTED_FLAW_CASES",
    "CONTRAST_PAIRS",
    "PlantedFlawCase",
    "PlantedFlawEntry",
    "ContrastPair",
]
