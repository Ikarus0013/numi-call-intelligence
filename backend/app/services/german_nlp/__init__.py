"""German NLP layer for V3 anti-sycophancy engine (NUM-846).

Provides five pure-function sub-detectors that feed the V3 tribunal:

1. **Hedging detector** — Konjunktiv-II + Modalpartikel detection with
   false-positive suppression for polite-request Konjunktiv forms.
2. **Separable-verb reunification** — recognises split ("stellt ... vor")
   and pre-joined ("vorstellen") commitment verbs.
3. **Noun decompounding** — splits compound nouns for keyword expansion
   ("Rahmenvertrag" → ["rahmen", "vertrag"]).
4. **Modalpartikel-aware keyword counting** — counts keyword occurrences
   with hedging-context weight so "Budgetfreigabe" in a stall counts less.
5. **Backchannel-aware metrics** — excludes "ja/genau/mhm" overlaps from
   the interruption counter; adds ``backchannel_count`` to the metrics dict.

All functions are pure Python with no external NLP dependencies.
"""

from __future__ import annotations

from app.services.german_nlp.backchannel import (
    compute_backchannel_aware_metrics,
    interruption_count_backchannel_aware,
    is_backchannel,
)
from app.services.german_nlp.decompound import (
    DecompoundResult,
    decompound,
    keyword_variants,
)
from app.services.german_nlp.hedging import (
    HedgeResult,
    detect_hedge,
)
from app.services.german_nlp.keyword_counting import (
    KeywordCountResult,
    count_keyword_in_segments,
    count_keywords_in_segments,
)
from app.services.german_nlp.separable_verbs import (
    SeparableVerbMatch,
    find_commitment_verbs,
)

__all__ = [
    # hedging
    "HedgeResult",
    "detect_hedge",
    # separable verbs
    "SeparableVerbMatch",
    "find_commitment_verbs",
    # decompounding
    "DecompoundResult",
    "decompound",
    "keyword_variants",
    # keyword counting
    "KeywordCountResult",
    "count_keyword_in_segments",
    "count_keywords_in_segments",
    # backchannel
    "is_backchannel",
    "interruption_count_backchannel_aware",
    "compute_backchannel_aware_metrics",
]
