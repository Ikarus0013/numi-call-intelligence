"""German noun decompounding for keyword expansion (NUM-846).

German compound nouns ("Verkaufsgespräch", "Rahmenvertrag") are formed by
concatenating two or more constituent words, sometimes with a linking morpheme
(-s-, -es-, -n-, -en-, -er-, -e-). This module splits a compound word into its
constituent parts so that a keyword search for "Vertrag" also matches
"Rahmenvertrag", "Jahresvertrag", etc.

Input:  A single German word (title-case or lower-case).
Output: DecompoundResult — list of component strings and confidence.

Design contract:
- Pure function: no I/O, no LLM, no randomness.
- No external NLP libraries; rule-based trie/vocabulary split.
- Uses a curated B2B-domain vocabulary.  Unknown compounds are returned as-is
  with confidence=0.
- Downstream keyword-counting uses the component list for fuzzy matching.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Linking morphemes tried during split (in priority order)
# ---------------------------------------------------------------------------

_LINKING_MORPHEMES: tuple[str, ...] = (
    "es",   # Bundestag → Bund+es+tag
    "s",    # Verkaufsgespräch → Verkauf+s+gespräch
    "ns",   # Namensliste → Namen+s → covered by "s"
    "en",   # Kundendaten → Kunden+daten
    "n",    # Bahnhof → Bahn+hof (no linker here, but "n" can be)
    "er",   # Kindergarten → Kinder+garten
    "e",    # Hundefutter → Hunde+futter
    "",     # direct join: Stadtrat → Stadt+rat
)

# ---------------------------------------------------------------------------
# B2B domain vocabulary
# (words that are valid split candidates)
# ---------------------------------------------------------------------------

_VOCAB: frozenset[str] = frozenset({
    # Deal / contract
    "vertrag", "vertrags", "vertragsbedingung",
    "rahmen", "jahres", "jahres", "laufzeit",
    "angebot", "angebots",
    "bestellung", "bestellungs",
    "auftrag", "auftrags",
    "abschluss", "abschlusses",
    "kündigung", "kündigungs",
    "verlängerung",
    # Sales process
    "verkauf", "verkaufs",
    "gespräch", "gesprächs",
    "termin", "termins",
    "demo", "vorstellung",
    "einführung", "einführungs",
    "pilot", "testphase",
    "bewertung", "evaluierung",
    "entscheidung", "entscheidungs",
    "budgetfreigabe", "budget",
    "freigabe", "freigaben",
    # Stakeholders
    "kunde", "kunden", "kunden",
    "lieferant", "lieferanten",
    "einkauf", "einkaufs",
    "management", "führungs", "führungskraft",
    "abteilung", "abteilungs",
    "verantwortliche", "verantwortlichen",
    # Metrics
    "umsatz", "umsatzes",
    "kosten", "kostens",
    "preis", "preises",
    "marge", "margen",
    "wachstum", "wachstums",
    "ziel", "ziele", "ziels",
    # Product/tech
    "system", "systems",
    "lösung", "lösungs",
    "plattform",
    "tool", "tools",
    "software",
    "integration", "integrations",
    "schnittstelle", "schnittstellen",
    "daten", "datenbank", "daten",
    "analyse", "analysen",
    "bericht", "berichts", "berichte",
    # Compliance
    "datenschutz", "datenschutzes",
    "compliance",
    "sicherheit", "sicherheits",
    "zertifizierung",
    # Common root words for splitting (roots only, never compound forms)
    "kauf", "käufer",
    "gespräch", "gespräche",
    "partner", "partnerschaft",
    "dienst", "dienstleister",
    "leiter", "leiterin",
    "rate", "raten",
    "zahl", "zahlung", "zahlungs",
    "jahr", "jahre", "jahres",
    "quartal", "quartals",
    "monat", "monats", "monate",
})

# Compound words that look like vocabulary hits but should be split instead.
# These are excluded from the exact-hit early return so the split algorithm runs.
_COMPOUND_EXCLUSIONS: frozenset[str] = frozenset({
    "budgetfreigabe",
    "verkaufsgespräch",
    "jahresumsatz",
    "rahmenvertrag",
    "jahresvertrag",
    "kundendaten",
    "datenschutz",
})

_WORD_RE = re.compile(r"[A-Za-zÄÖÜäöüß]+")


# ---------------------------------------------------------------------------
# Public dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DecompoundResult:
    """Result of decompounding a single German word.

    Fields
    ------
    original : str
        The input word (as provided).
    parts : list[str]
        List of constituent component strings (cleaned, lower-case).
        Length 1 means no split was found (returned as-is).
    linker : str
        The linking morpheme used between the last split, or "" if none.
    confidence : float
        0.0–1.0. Confidence that the split is correct.
        0.0 = no split found; 1.0 = exact vocabulary match.
    """

    original: str
    parts: list[str] = field(default_factory=list)
    linker: str = ""
    confidence: float = 0.0


# ---------------------------------------------------------------------------
# Main function
# ---------------------------------------------------------------------------


def decompound(word: str) -> DecompoundResult:
    """Split a German compound noun into its constituent parts.

    Only tries two-way splits (left + linker + right) for now, which covers
    the vast majority of B2B compound terms.  Deeply-nested compounds like
    "Rahmenvertragsverhandlung" are split at the rightmost vocabulary boundary.

    Parameters
    ----------
    word : str
        A single German word.  May be title-case or lower-case.

    Returns
    -------
    DecompoundResult
        ``.parts`` has >=2 elements on success, or [original_lower] on failure.
    """
    if not word:
        return DecompoundResult(original=word, parts=[], linker="", confidence=0.0)

    lower = word.lower().strip()

    # Exact hit: the word itself is in vocabulary → no split needed.
    # Excludes known compound forms so the split algorithm still runs on them.
    if lower in _VOCAB and lower not in _COMPOUND_EXCLUSIONS:
        return DecompoundResult(
            original=word, parts=[lower], linker="", confidence=1.0
        )

    # Try splitting from the right: for each possible split point, check if
    # (left + optional linker) produces a known left root and a known right.
    best: DecompoundResult | None = None

    # Try all split points from right to left (prefer shorter right parts)
    for split_pos in range(len(lower) - 2, 1, -1):
        right = lower[split_pos:]
        if right not in _VOCAB:
            continue
        left_chunk = lower[:split_pos]
        # Try each linking morpheme
        for linker in _LINKING_MORPHEMES:
            if linker and left_chunk.endswith(linker):
                left = left_chunk[: -len(linker)]
            elif not linker:
                left = left_chunk
            else:
                continue
            if not left:
                continue
            if left in _VOCAB or len(left) >= 4:
                # Accept split if left part is either in vocab or
                # long enough to be plausible (>= 4 chars)
                conf = 1.0 if left in _VOCAB else 0.6
                candidate = DecompoundResult(
                    original=word,
                    parts=[left, right],
                    linker=linker,
                    confidence=conf,
                )
                if best is None or conf > best.confidence:
                    best = candidate
                break  # found a linker match for this split point

    if best is not None:
        return best

    # No split found
    return DecompoundResult(
        original=word, parts=[lower], linker="", confidence=0.0
    )


def keyword_variants(word: str) -> list[str]:
    """Return all keyword variants of a word including decompounded parts.

    Useful for expanding a search keyword so that compound forms are matched.

    Example
    -------
    >>> keyword_variants("Rahmenvertrag")
    ["rahmenvertrag", "rahmen", "vertrag"]
    """
    result = decompound(word)
    variants = [result.original.lower()]
    if result.confidence > 0 and len(result.parts) > 1:
        variants.extend(p for p in result.parts if p not in variants)
    return variants
