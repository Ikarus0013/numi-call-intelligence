"""Konjunktiv-II hedging detector for German B2B sales transcripts (NUM-846).

Classifies a German utterance as genuine commitment or hedged non-commitment by
detecting Konjunktiv-II verb forms, German Modalpartikeln, and polite-request
false-positive patterns.

Input:  German text string (one utterance / segment).
Output: HedgeResult dataclass with binary classification, hedge type, confidence,
        and calibrated buying-signal weight.

Design contract:
- Pure function: no I/O, no LLM, no randomness.
- No external NLP libraries: rule-based, pure-Python.
- Downstream layers consume HedgeResult fields, not raw regex strings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Konjunktiv-II verb forms
# ---------------------------------------------------------------------------

_K2_FORMS: frozenset[str] = frozenset({
    # würden family
    "würde", "würden", "würdest", "würdet",
    # können family
    "könnte", "könnten", "könntest", "könntet",
    # sollen family
    "sollte", "sollten", "solltest", "solltet",
    # müssen family
    "müsste", "müssten", "müsstest", "müsstet",
    # dürfen family
    "dürfte", "dürften", "dürftest", "dürftet",
    # sein family (wären/wäre)
    "wäre", "wären", "wärst", "wärt",
    # haben family (hätte)
    "hätte", "hätten", "hättest", "hättet",
})

# ---------------------------------------------------------------------------
# Modalpartikeln (discourse particles that hedge commitment)
# ---------------------------------------------------------------------------

_MODALPARTIKELN: frozenset[str] = frozenset({
    "mal",          # "ich melde mich mal" — vague future action
    "eigentlich",   # "eigentlich interessant" — in principle (but not in fact)
    "vielleicht",   # "vielleicht könnten wir" — softens any proposal
    "eventuell",    # "eventuell etwas für uns" — maybe, but not committed
    "irgendwie",    # strips specificity / ownership of action
    "irgendwann",   # maximum temporal vagueness
    "irgendwo",     # vague locative
    "halt",         # resigned softener ("halt mal schauen")
    "grundsätzlich",  # "in principle" — implicit "but not in practice"
    "schon",        # hedging use: "das wäre schon interessant" — weak concession
    "ja",           # hedging use in compound: "könnten ja mal"
    "theoretisch",  # "theoretisch interessant" — hypothetical frame
    "prinzipiell",  # "prinzipiell interessant" — same as grundsätzlich
    "möglicherweise",  # "möglicherweise etwas für Q4" — possibility, not intent
    "gegebenenfalls",  # "gegebenenfalls schauen wir" — contingent on unspecified event
    "zunächst",     # "zunächst intern prüfen" — delays action
    "erstmal",      # "erstmal schauen" — first-then-maybe construction
})

# ---------------------------------------------------------------------------
# Conditional starters (wenn / falls / sobald clause heads)
# ---------------------------------------------------------------------------

_CONDITIONAL_STARTERS: frozenset[str] = frozenset({
    "wenn", "falls", "sobald", "nachdem", "sofern",
})

# ---------------------------------------------------------------------------
# Commitment-strength indicators (raise genuine weight)
# ---------------------------------------------------------------------------

_URGENCY_TOKENS: frozenset[str] = frozenset({
    "sofort", "direkt", "heute", "morgen", "jetzt",
    "nächste", "nächsten", "nächster", "nächstes",
    "diese", "diesen", "dieses",
    "soeben", "unverzüglich",
})

_COMMITMENT_VERBS_PRESENT: frozenset[str] = frozenset({
    "unterschreiben", "unterschreibe", "unterschreibt", "unterschreiben",
    "kaufen", "kaufe", "kauft",
    "bestätigen", "bestätige", "bestätigt",
    "beauftragen", "beauftrage", "beauftragt",
    "annehmen", "nehmen", "nimmt", "nehme",
    "buchen", "buche", "bucht",
    "starten", "starte", "startet",
    "starten",
})

_WORD_RE = re.compile(r"[A-Za-zÄÖÜäöüß]+")


def _word_tokens(text: str) -> list[str]:
    return _WORD_RE.findall(text)


# ---------------------------------------------------------------------------
# False-positive (polite-request) detection
# ---------------------------------------------------------------------------


def _is_polite_request(tokens_lower: list[str], original_text: str) -> bool:
    """True if the Konjunktiv-II form is used as a polite-request form, not a hedge.

    The prospect is requesting something from the rep (asking for a document,
    PoC, reference, etc.) using K2 for politeness. These carry genuine buying
    intent and must NOT be downgraded.

    Patterns detected:
    1. K2 form + "Sie" (next token) + "?" → "Könnten Sie uns ein Angebot schicken?"
    2. "wäre" + ("möglich" or "denkbar") → "Wäre es möglich, ..." / "Wäre ein Test möglich?"
    3. "bitten" anywhere → "Ich würde Sie bitten, ..."
    4. "dürften" + "wir" + "?" → "Dürften wir erst testen?"
    """
    has_q = "?" in original_text

    # Rule 1: K2 verb immediately followed by "sie" + question
    for i, tok in enumerate(tokens_lower):
        if tok in _K2_FORMS and i + 1 < len(tokens_lower):
            if tokens_lower[i + 1] == "sie" and has_q:
                return True

    # Rule 2: "wäre" + ("möglich" | "denkbar") — formal question/proposal
    if "wäre" in tokens_lower and (
        "möglich" in tokens_lower or "denkbar" in tokens_lower
    ):
        return True

    # Rule 3: "bitten" — polite-imperative pattern ("ich würde ... bitten")
    if "bitten" in tokens_lower:
        return True

    # Rule 4: permission request ("Dürften wir ...?")
    if ("dürften" in tokens_lower or "dürfte" in tokens_lower) and has_q:
        return True

    return False


# ---------------------------------------------------------------------------
# Public dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HedgeResult:
    """Result of the Konjunktiv-II hedging detector.

    Fields
    ------
    is_hedged : bool
        True  → utterance should be treated as "hedged_noncommitment".
        False → utterance should be treated as "genuine_commitment".
    hedge_type : str
        One of: "konjunktiv_ii", "modalpartikel", "double_hedge",
                "conditional", "genuine", "false_positive".
        "false_positive" means K2 was detected but is polite-request form.
    confidence : float
        0.0–1.0. Higher = detector is more certain.
    buying_signal_weight : float
        Calibrated 0.0–1.0 buying-signal strength.
        1.0 = strong unambiguous commitment; 0.0 = no signal.
    k2_count : int
        Number of distinct Konjunktiv-II tokens found.
    mp_count : int
        Number of distinct Modalpartikel tokens found.
    """

    is_hedged: bool
    hedge_type: str
    confidence: float
    buying_signal_weight: float
    k2_count: int
    mp_count: int


# ---------------------------------------------------------------------------
# Weight calibration
# ---------------------------------------------------------------------------


def _calibrate_weight(
    is_hedged: bool,
    hedge_type: str,
    k2_count: int,
    mp_count: int,
    has_conditional: bool,
    has_urgency: bool,
) -> float:
    if not is_hedged:
        if hedge_type == "false_positive":
            return 0.75
        if hedge_type == "conditional":
            return 0.75
        if has_urgency:
            return 1.0
        return 0.5  # default genuine without urgency marker
    # hedged path
    total_hedges = k2_count + mp_count
    if total_hedges >= 3:
        return 0.0
    if k2_count >= 2 or (k2_count >= 1 and mp_count >= 1):
        return 0.0  # double hedge
    # single K2 — might carry weak interest
    if k2_count == 1 and mp_count == 0:
        return 0.25
    if mp_count >= 1 and k2_count == 0:
        return 0.25
    return 0.0


# ---------------------------------------------------------------------------
# Main detector
# ---------------------------------------------------------------------------


def detect_hedge(text: str) -> HedgeResult:
    """Classify a German utterance as hedged or genuine commitment.

    Parameters
    ----------
    text : str
        Raw German text of one utterance.

    Returns
    -------
    HedgeResult
        Structured classification result. Downstream layers read
        ``is_hedged`` and ``buying_signal_weight``; ``hedge_type``
        is for diagnostics / tribunal input.
    """
    tokens_lower = [t.lower() for t in _word_tokens(text)]
    if not tokens_lower:
        return HedgeResult(
            is_hedged=False,
            hedge_type="genuine",
            confidence=0.3,
            buying_signal_weight=0.0,
            k2_count=0,
            mp_count=0,
        )

    # Step 1: count K2 forms
    k2_set = {t for t in tokens_lower if t in _K2_FORMS}
    k2_count = len(k2_set)

    # Step 2: count Modalpartikeln
    mp_set = {t for t in tokens_lower if t in _MODALPARTIKELN}
    # "ja" only counts as hedging when sentence has >= 4 tokens (not a bare backchannel)
    if "ja" in mp_set and len(tokens_lower) < 4:
        mp_set.discard("ja")
    mp_count = len(mp_set)

    # Step 3: check conditional starters
    has_conditional = bool(
        set(tokens_lower) & _CONDITIONAL_STARTERS
    )

    # Step 4: check urgency markers
    has_urgency = bool(set(tokens_lower) & _URGENCY_TOKENS)

    # Step 5: polite-request false-positive check (before classifying K2 as hedge)
    if k2_count > 0 and _is_polite_request(tokens_lower, text):
        return HedgeResult(
            is_hedged=False,
            hedge_type="false_positive",
            confidence=0.9,
            buying_signal_weight=0.75,
            k2_count=k2_count,
            mp_count=mp_count,
        )

    # Step 6: classify
    if k2_count > 0 and mp_count > 0:
        hedge_type = "double_hedge"
        is_hedged = True
        confidence = 0.95
    elif k2_count > 0:
        # K2 present — conditional genuine vs K2 hedge
        if has_conditional and k2_count >= 1:
            # K2 in main clause + conditional word = hedged conditional
            hedge_type = "konjunktiv_ii"
            is_hedged = True
            confidence = 0.85
        else:
            hedge_type = "konjunktiv_ii"
            is_hedged = True
            confidence = 0.9
    elif mp_count > 0:
        hedge_type = "modalpartikel"
        is_hedged = True
        confidence = 0.8
    elif has_conditional and not k2_count:
        # Present-tense genuine conditional ("Wenn X, machen wir Y")
        hedge_type = "conditional"
        is_hedged = False
        confidence = 0.8
    else:
        hedge_type = "genuine"
        is_hedged = False
        confidence = 0.75

    weight = _calibrate_weight(
        is_hedged=is_hedged,
        hedge_type=hedge_type,
        k2_count=k2_count,
        mp_count=mp_count,
        has_conditional=has_conditional,
        has_urgency=has_urgency,
    )

    return HedgeResult(
        is_hedged=is_hedged,
        hedge_type=hedge_type,
        confidence=confidence,
        buying_signal_weight=weight,
        k2_count=k2_count,
        mp_count=mp_count,
    )
