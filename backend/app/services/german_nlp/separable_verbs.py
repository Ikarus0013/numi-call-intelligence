"""Separable-verb reunification for German commitment-signal detection (NUM-846).

German separable verbs ("Trennbare Verben") place their prefix at the end of
the clause: "Ich sage zu" (zusagen = to commit), "Wir steigen ein" (einsteigen =
to join). Naive keyword search for "zusagen" misses "sage ... zu". This module
reunifies split forms and recognises pre-joined infinitives in Konjunktiv-II
constructions.

Input:  German text string (one utterance).
Output: SeparableVerbMatch list — each match carries the recognised infinitive,
        the conjugated stem token, and the detached prefix token.

Design contract:
- Pure function: no I/O, no LLM, no randomness.
- No external NLP libraries.
- Only commitment-relevant verbs are tracked (buying-signal use case).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_WORD_RE = re.compile(r"[A-Za-zÄÖÜäöüß]+")


# ---------------------------------------------------------------------------
# Commitment verb table
# (prefix, frozenset_of_conjugated_stem_forms, infinitive)
#
# stem_forms includes all expected inflections (1sg/2sg/3sg/1pl/3pl,
# plus common Konjunktiv-I/II forms where the stem appears bare).
# ---------------------------------------------------------------------------

_COMMITMENT_PAIRS: list[tuple[str, frozenset[str], str]] = [
    # zusagen — to commit/confirm
    (
        "zu",
        frozenset({
            "sage", "sagst", "sagt", "sagen",
            "sagte", "sagten",
        }),
        "zusagen",
    ),
    # einsteigen — to board/join (a deal or platform)
    (
        "ein",
        frozenset({
            "steige", "steigst", "steigt", "steigen",
            "stieg", "stiegen",
        }),
        "einsteigen",
    ),
    # mitmachen — to participate/join
    (
        "mit",
        frozenset({
            "mache", "machst", "macht", "machen",
            "machte", "machten",
        }),
        "mitmachen",
    ),
    # zustimmen — to agree/approve
    (
        "zu",
        frozenset({
            "stimme", "stimmst", "stimmt", "stimmen",
            "stimmte", "stimmten",
        }),
        "zustimmen",
    ),
    # zurückrufen — to call back
    (
        "zurück",
        frozenset({
            "rufe", "rufst", "ruft", "rufen",
            "rief", "riefen",
        }),
        "zurückrufen",
    ),
    # weiterreichen — to escalate/pass on (champion signal)
    (
        "weiter",
        frozenset({
            "reiche", "reichst", "reicht", "reichen",
            "reichte", "reichten",
        }),
        "weiterreichen",
    ),
    # weiterleiten — to forward/escalate
    (
        "weiter",
        frozenset({
            "leite", "leitest", "leitet", "leiten",
            "leitete", "leiteten",
        }),
        "weiterleiten",
    ),
    # anfangen — to begin/start
    (
        "an",
        frozenset({
            "fange", "fängst", "fängt", "fangen",
            "fing", "fingen",
        }),
        "anfangen",
    ),
    # durchziehen — to follow through (colloquial commitment)
    (
        "durch",
        frozenset({
            "ziehe", "ziehst", "zieht", "ziehen",
            "zog", "zogen",
        }),
        "durchziehen",
    ),
    # annehmen — to accept (an offer)
    (
        "an",
        frozenset({
            "nehme", "nimmst", "nimmt", "nehmen",
            "nahm", "nahmen",
        }),
        "annehmen",
    ),
    # freigeben — to authorise/release (budget)
    (
        "frei",
        frozenset({
            "gebe", "gibst", "gibt", "geben",
            "gab", "gaben",
        }),
        "freigeben",
    ),
    # weitermachen — to continue
    (
        "weiter",
        frozenset({
            "mache", "machst", "macht", "machen",
            "machte", "machten",
        }),
        "weitermachen",
    ),
    # anrufen — to call
    (
        "an",
        frozenset({
            "rufe", "rufst", "ruft", "rufen",
            "rief", "riefen",
        }),
        "anrufen",
    ),
    # abschließen — to close / conclude
    (
        "ab",
        frozenset({
            "schließe", "schließt", "schließen",
            "schloss", "schlossen",
        }),
        "abschließen",
    ),
]

# Pre-joined infinitives that appear in K2 constructions ("würde einsteigen")
# or as a standalone token in the sentence. Searching these directly is fast.
_KNOWN_COMMITMENT_INFINITIVES: frozenset[str] = frozenset(
    infinitive for _, _, infinitive in _COMMITMENT_PAIRS
) | frozenset({
    # Inseparable but commitment-bearing verbs that should be recognised
    "unterschreiben",
    "unterzeichnen",
    "beauftragen",
    "bestätigen",
    "kaufen",
    "buchen",
    "starten",
})


# ---------------------------------------------------------------------------
# Public dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SeparableVerbMatch:
    """A separable verb identified in a text segment.

    Fields
    ------
    infinitive : str
        Reunified infinitive form (e.g. "einsteigen").
    stem_token : str
        The conjugated stem token as it appeared in the text.
        Empty string when the infinitive was found pre-joined.
    prefix_token : str
        The detached prefix token.
        Empty string when the infinitive was found pre-joined.
    is_split_form : bool
        True when stem and prefix were found in separate positions.
    """

    infinitive: str
    stem_token: str
    prefix_token: str
    is_split_form: bool


# ---------------------------------------------------------------------------
# Main function
# ---------------------------------------------------------------------------


def find_commitment_verbs(text: str) -> list[SeparableVerbMatch]:
    """Return commitment-verb matches found in a German utterance.

    Handles two patterns:
    1. Split form: "steigen ... ein" → SeparableVerbMatch("einsteigen", ...)
    2. Pre-joined infinitive in K2/modal construction: "würde einsteigen" →
       SeparableVerbMatch("einsteigen", stem_token="", ...)

    Parameters
    ----------
    text : str
        Raw German utterance text.

    Returns
    -------
    list[SeparableVerbMatch]
        Deduplicated list of matches.  May be empty.
    """
    tokens = [t.lower() for t in _WORD_RE.findall(text)]
    found: dict[str, SeparableVerbMatch] = {}

    # Pass 1: pre-joined infinitives
    for tok in tokens:
        if tok in _KNOWN_COMMITMENT_INFINITIVES and tok not in found:
            found[tok] = SeparableVerbMatch(
                infinitive=tok,
                stem_token="",
                prefix_token="",
                is_split_form=False,
            )

    # Pass 2: split verb forms — stem first, prefix later in clause
    for prefix, stems, infinitive in _COMMITMENT_PAIRS:
        if infinitive in found:
            # Already matched as pre-joined; don't double-count
            continue
        stem_pos = -1
        stem_tok = ""
        for i, tok in enumerate(tokens):
            if tok in stems:
                stem_pos = i
                stem_tok = tok
                break
        if stem_pos < 0:
            continue
        for j in range(stem_pos + 1, len(tokens)):
            if tokens[j] == prefix:
                found[infinitive] = SeparableVerbMatch(
                    infinitive=infinitive,
                    stem_token=stem_tok,
                    prefix_token=prefix,
                    is_split_form=True,
                )
                break

    return list(found.values())
