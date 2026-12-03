"""Konjunktiv-II hedging labeled items for the V3 L2 German layer (NUM-842).

Labeled German sentences distinguishing genuine commitment from hedged
non-commitment.  Used by the P1 hedging detector and the buying-signal
calibration step.

Coverage categories (NUM-842 Done-when: >=100 items, Modalpartikel + separable-verb):

  genuine         - strong unhedged commitment / buying signal
  konjunktiv_ii   - Konjunktiv-II verb forms that de-commit
                    (würde, könnte, sollte, müsste, dürfte, wäre)
  modalpartikel   - German discourse particles that soften apparent commitment
                    (mal, eigentlich, vielleicht, eventuell, irgendwie, schon, halt)
  separable_verb  - separable-verb cases where reunification changes the
                    buying-signal weight (zusagen, einsteigen, mitmachen, etc.)
  double_hedge    - Konjunktiv-II combined with Modalpartikel or conditional
  conditional     - explicit condition before commitment fires
  false_positive  - polite Konjunktiv-II forms that are genuine requests /
                    signals (not hedges); detector must NOT downgrade these

Label values:
  "genuine_commitment"    - the utterance commits or strongly signals purchase intent
  "hedged_noncommitment"  - the utterance withholds commitment via grammatical hedging

Buying signal weight (buying_signal_weight):
  1.0   strong — unambiguous commitment / budget / timeline confirmed
  0.75  medium-strong — intent clear, one qualification away from commit
  0.5   medium — possible interest, no commitment
  0.25  weak — vague openness, no timeline
  0.0   none — no signal despite apparent topic relevance

Speaker values: "prospect" (primary use case) | "rep" (rep-side hedging)
"""

from __future__ import annotations

from dataclasses import dataclass

HEDGING_TYPES: frozenset[str] = frozenset({
    "genuine",
    "konjunktiv_ii",
    "modalpartikel",
    "separable_verb",
    "double_hedge",
    "conditional",
    "false_positive",
})


@dataclass(frozen=True)
class HedgingItem:
    """One labeled hedging fixture item."""

    item_id: str
    text: str
    label: str               # "genuine_commitment" | "hedged_noncommitment"
    hedging_type: str        # one of HEDGING_TYPES
    buying_signal_weight: float  # 0.0 – 1.0
    speaker: str             # "prospect" | "rep"
    explanation: str


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _item(
    item_id: str,
    text: str,
    label: str,
    hedging_type: str,
    buying_signal_weight: float,
    explanation: str,
    speaker: str = "prospect",
) -> HedgingItem:
    return HedgingItem(
        item_id=item_id,
        text=text,
        label=label,
        hedging_type=hedging_type,
        buying_signal_weight=buying_signal_weight,
        speaker=speaker,
        explanation=explanation,
    )


_G = "genuine_commitment"
_H = "hedged_noncommitment"

# ---------------------------------------------------------------------------
# GENUINE COMMITMENTS  (items H01–H25)
# ---------------------------------------------------------------------------

_GENUINE_ITEMS: tuple[HedgingItem, ...] = (
    _item("H01", "Wir machen das.",
          _G, "genuine", 1.0,
          "Direct present-tense commitment; no modal, no hedging particle."),

    _item("H02", "Schicken Sie mir den Vertrag.",
          _G, "genuine", 1.0,
          "Imperative request for the contract; unambiguous purchase intent."),

    _item("H03", "Ich kaufe das.",
          _G, "genuine", 1.0,
          "First-person present-tense commitment to purchase."),

    _item("H04", "Wir steigen ein.",
          _G, "separable_verb", 1.0,
          "Separable verb 'einsteigen' (to board/join) in present tense = genuine commitment."),

    _item("H05", "Das passt, wir ziehen das durch.",
          _G, "genuine", 1.0,
          "'Durchziehen' = to follow through; colloquial but unambiguous commitment."),

    _item("H06", "Wir unterschreiben nächste Woche.",
          _G, "genuine", 1.0,
          "Explicit timeline ('nächste Woche') + commitment verb; strong signal."),

    _item("H07", "Ich sage zu.",
          _G, "separable_verb", 1.0,
          "Separable verb 'zusagen' (to commit/confirm) in present tense; direct."),

    _item("H08", "Wir machen mit.",
          _G, "separable_verb", 1.0,
          "Separable verb 'mitmachen' (to participate/join) in present tense."),

    _item("H09", "Das klingt gut, fangen wir an.",
          _G, "genuine", 1.0,
          "'Anfangen' = let's start; combined with positive evaluation = commitment."),

    _item("H10", "Ich buche das direkt.",
          _G, "genuine", 1.0,
          "'Direkt' intensifier + booking verb; strong buying signal."),

    _item("H11", "Nächste Woche schicke ich Ihnen die Bestellung.",
          _G, "genuine", 1.0,
          "Explicit timeline + future-action verb; strong buying signal."),

    _item("H12", "Der CFO hat das Budget für Q3 bereits freigegeben.",
          _G, "genuine", 1.0,
          "Budget authorization stated as completed fact; the strongest buying signal tier."),

    _item("H13", "Wir nehmen Tier 2.",
          _G, "genuine", 1.0,
          "Direct product-tier selection with no hedging; upsell acceptance."),

    _item("H14", "Wir starten im Oktober.",
          _G, "genuine", 1.0,
          "Named month + commitment verb; explicit timeline removes ambiguity."),

    _item("H15", "Das Budget haben wir, wir machen weiter.",
          _G, "genuine", 1.0,
          "Budget availability confirmed; continuation verb = commitment."),

    _item("H16", "Ich unterschreibe noch heute.",
          _G, "genuine", 1.0,
          "Same-day signature commitment; maximum urgency signal."),

    _item("H17", "Schicken Sie mir die SOW bis Freitag.",
          _G, "genuine", 1.0,
          "Deadline-bound request for deal document; strong intent signal."),

    _item("H18", "Wir sind dabei, schicken Sie die Unterlagen.",
          _G, "genuine", 1.0,
          "'Wir sind dabei' = we're in; document request confirms deal intent."),

    _item("H19", "Ich bin dabei.",
          _G, "genuine", 1.0,
          "Colloquial commitment; 'dabei sein' = to be in/participating."),

    _item("H20", "Wir haben uns entschieden, wir wollen starten.",
          _G, "genuine", 1.0,
          "Decision stated as completed fact followed by 'wollen starten'."),

    _item("H21", "Schicken Sie mir ein Angebot — wir unterschreiben noch diesen Monat.",
          _G, "genuine", 1.0,
          "Calendar deadline + signature verb; explicit urgency."),

    _item("H22", "Die Entscheidung ist gefallen: wir machen das.",
          _G, "genuine", 1.0,
          "Explicitly framed as a completed decision; strongest possible signal."),

    _item("H23", "Ich beauftrage Sie hiermit.",
          _G, "genuine", 1.0,
          "Formal commissioning verb 'beauftragen'; legal-weight commitment."),

    _item("H24", "Wir nehmen das Angebot an.",
          _G, "genuine", 1.0,
          "'Annehmen' = to accept; direct acceptance of offer."),

    _item("H25", "Bestätigt — wir starten mit der Einführung am 1. Oktober.",
          _G, "genuine", 1.0,
          "Explicit confirmation word + named start date."),
)

# ---------------------------------------------------------------------------
# KONJUNKTIV-II HEDGES  (items H26–H55)
# ---------------------------------------------------------------------------

_KONJUNKTIV_II_ITEMS: tuple[HedgingItem, ...] = (
    _item("H26", "Wir würden uns das gerne nochmal überlegen.",
          _H, "konjunktiv_ii", 0.0,
          "'Würden überlegen' = Konjunktiv II of überlegen; classic stall signal."),

    _item("H27", "Man könnte eventuell mal darüber nachdenken.",
          _H, "konjunktiv_ii", 0.0,
          "Triple hedge: impersonal 'man' + 'könnte' + 'eventuell'; no commitment."),

    _item("H28", "Wir würden uns melden, wenn wir mehr wissen.",
          _H, "konjunktiv_ii", 0.0,
          "Conditional würden-form; future action contingent on unspecified event."),

    _item("H29", "Das könnte für uns interessant sein.",
          _H, "konjunktiv_ii", 0.25,
          "'Könnte sein' = Konjunktiv II; interest without commitment."),

    _item("H30", "Ich müsste das erstmal intern abstimmen.",
          _H, "konjunktiv_ii", 0.0,
          "'Müsste' = Konjunktiv II of müssen; internal dependency blocks commitment."),

    _item("H31", "Wir sollten vielleicht einen Termin finden.",
          _H, "konjunktiv_ii", 0.25,
          "'Sollten' + 'vielleicht' = doubly softened suggestion, not commitment."),

    _item("H32", "Das wäre möglicherweise etwas für Q4.",
          _H, "konjunktiv_ii", 0.0,
          "'Wäre' + 'möglicherweise' + future-quarter deferral; no buy signal."),

    _item("H33", "Ich würde das gerne meiner Führungskraft vorstellen.",
          _H, "konjunktiv_ii", 0.25,
          "Champion signal (escalation intent) but wrapped in Konjunktiv; not a close."),

    _item("H34", "Wir könnten uns das vorstellen, wenn der Preis stimmt.",
          _H, "konjunktiv_ii", 0.25,
          "'Könnten vorstellen' + price condition; hedged and conditional."),

    _item("H35", "Das wäre theoretisch interessant.",
          _H, "konjunktiv_ii", 0.0,
          "'Theoretisch' + 'wäre' = explicit hypothetical framing; no signal."),

    _item("H36", "Ich würde sagen, wir brauchen noch ein bisschen Zeit.",
          _H, "konjunktiv_ii", 0.0,
          "'Würde sagen' softens even the stall itself; strong stall signal."),

    _item("H37", "Wir müssten die Compliance-Abteilung erst fragen.",
          _H, "konjunktiv_ii", 0.0,
          "'Müssten' + organizational gatekeeper = explicit stall."),

    _item("H38", "Das könnte grundsätzlich passen.",
          _H, "konjunktiv_ii", 0.25,
          "'Könnte passen' = Konjunktiv II; 'grundsätzlich' = in principle, not in practice."),

    _item("H39", "Wir würden das intern prüfen müssen.",
          _H, "konjunktiv_ii", 0.0,
          "Nested Konjunktiv II + internal process dependency; stall."),

    _item("H40", "Man müsste das mal genauer anschauen.",
          _H, "konjunktiv_ii", 0.0,
          "Impersonal subject + 'müsste' + 'mal'; deeply hedged, no signal."),

    _item("H41", "Ich könnte das nächste Woche ansprechen.",
          _H, "konjunktiv_ii", 0.0,
          "'Könnte' = maybe; no commitment to next week action."),

    _item("H42", "Das wäre eine Option, die wir uns merken.",
          _H, "konjunktiv_ii", 0.0,
          "'Wäre eine Option' = hypothetical framing; 'merken' = parking it."),

    _item("H43", "Wir würden da gerne mehr Details haben wollen.",
          _H, "konjunktiv_ii", 0.0,
          "Nested 'würden ... haben wollen'; heavily hedged information request."),

    _item("H44", "Das sollte eigentlich machbar sein.",
          _H, "konjunktiv_ii", 0.0,
          "'Sollte' + 'eigentlich' = hedged supposition; not a commitment."),

    _item("H45", "Ich würde das nicht ausschließen.",
          _H, "konjunktiv_ii", 0.25,
          "Double negative hedge: not excluded ≠ committed. Very weak signal."),

    _item("H46", "Wir könnten uns eine Pilotphase vorstellen.",
          _H, "konjunktiv_ii", 0.25,
          "Pilot framing + 'könnten vorstellen'; interest but no commitment date."),

    _item("H47", "Das müsste man nochmal besprechen.",
          _H, "konjunktiv_ii", 0.0,
          "Impersonal 'man' + 'müsste' = nobody owns the action; stall."),

    _item("H48", "Ich würde das meinem Team zeigen wollen.",
          _H, "konjunktiv_ii", 0.25,
          "Champion intent (team exposure) but 'würde ... wollen' = not committed."),

    _item("H49", "Wir sollten das auf die Agenda für nächstes Quartal setzen.",
          _H, "konjunktiv_ii", 0.0,
          "'Nächstes Quartal' deferral + 'sollten'; no current-quarter signal."),

    _item("H50", "Das wäre eventuell etwas für uns.",
          _H, "konjunktiv_ii", 0.0,
          "'Wäre' + 'eventuell' = two-layer hedge; near-zero buying signal."),

    _item("H51", "Wir könnten das in Betracht ziehen.",
          _H, "konjunktiv_ii", 0.25,
          "'Könnten' + 'in Betracht ziehen'; hedged consideration, no timeline."),

    _item("H52", "Ich müsste noch mal mit dem Einkauf reden.",
          _H, "konjunktiv_ii", 0.0,
          "Procurement gatekeeper + 'müsste'; classic procurement stall."),

    _item("H53", "Das würde uns schon interessieren, aber...",
          _H, "konjunktiv_ii", 0.25,
          "Interest word + 'aber' signals incoming objection; wait for the objection."),

    _item("H54", "Wir sollten erst unsere aktuelle Lösung evaluieren.",
          _H, "konjunktiv_ii", 0.0,
          "Status-quo defence framed as 'sollten'; classic competitive stall."),

    _item("H55", "Das könnte interessant werden.",
          _H, "konjunktiv_ii", 0.0,
          "Future-tense prediction with Konjunktiv II; no action, no timeline."),
)

# ---------------------------------------------------------------------------
# MODALPARTIKEL HEDGES  (items H56–H75)
# ---------------------------------------------------------------------------

_MODALPARTIKEL_ITEMS: tuple[HedgingItem, ...] = (
    _item("H56", "Ich melde mich dann mal.",
          _H, "modalpartikel", 0.0,
          "'Mal' softens the follow-up promise into a vague maybe; classic ghost signal."),

    _item("H57", "Wir schauen da eigentlich gerne mal rein.",
          _H, "modalpartikel", 0.0,
          "'Eigentlich' + 'mal' = double hedging; openness without commitment."),

    _item("H58", "Da könnte eigentlich schon was gehen.",
          _H, "modalpartikel", 0.0,
          "'Eigentlich' + 'schon' = softening particles + Konjunktiv; three hedges."),

    _item("H59", "Ich bespreche das mal intern.",
          _H, "modalpartikel", 0.0,
          "'Mal' turns an apparent action into a low-priority vague task."),

    _item("H60", "Schicken Sie mir halt erstmal die Unterlagen.",
          _H, "modalpartikel", 0.25,
          "'Halt' (resigned) + 'erstmal' (first, then we'll see); stalling behind info request."),

    _item("H61", "Wir überlegen das noch mal.",
          _H, "modalpartikel", 0.0,
          "'Noch mal' = reconsideration; the decision is not made."),

    _item("H62", "Ich komme da eigentlich schon wieder auf Sie zu.",
          _H, "modalpartikel", 0.0,
          "Three Modalpartikeln ('eigentlich', 'schon', 'wieder') cancel the apparent promise."),

    _item("H63", "Das muss man irgendwie noch besprechen.",
          _H, "modalpartikel", 0.0,
          "'Irgendwie' = vaguely/somehow; strips ownership of next action."),

    _item("H64", "Wir sehen das mal.",
          _H, "modalpartikel", 0.0,
          "Bare 'mal'; 'sehen' here = wait and see, not act. Common dismissal."),

    _item("H65", "Ich schaue mal, was sich machen lässt.",
          _H, "modalpartikel", 0.0,
          "'Mal' + passive 'sich machen lässt'; nobody owns the outcome."),

    _item("H66", "Das klingt eigentlich interessant.",
          _H, "modalpartikel", 0.25,
          "'Eigentlich' qualifies 'interessant'; interest hedged back toward lukewarm."),

    _item("H67", "Wir prüfen das halt noch.",
          _H, "modalpartikel", 0.0,
          "'Halt' (resignation) + 'noch' (not yet done); no timeline, no owner."),

    _item("H68", "Ich bin eigentlich offen dafür.",
          _H, "modalpartikel", 0.25,
          "'Eigentlich' qualifies openness; the word signals latent doubt."),

    _item("H69", "Da wäre schon Potenzial, mal zu sehen.",
          _H, "modalpartikel", 0.0,
          "Konjunktiv 'wäre' + 'schon' + 'mal'; triply softened observation."),

    _item("H70", "Das müssen wir noch irgendwie klären.",
          _H, "modalpartikel", 0.0,
          "'Irgendwie' removes specificity; action exists but is unowned."),

    _item("H71", "Ich melde mich dann irgendwann mal.",
          _H, "modalpartikel", 0.0,
          "'Irgendwann' + 'mal' = maximum temporal vagueness; ghosting signal."),

    _item("H72", "Da müssten wir ja erstmal intern grünes Licht bekommen.",
          _H, "modalpartikel", 0.0,
          "Konjunktiv 'müssten' + 'ja' (self-evidently) + 'erstmal'; multi-layer stall."),

    _item("H73", "Das ist halt so eine Sache.",
          _H, "modalpartikel", 0.0,
          "'Halt' signals resigned ambivalence; implicit objection without specifics."),

    _item("H74", "Ich würde das eigentlich schon so sehen.",
          _H, "modalpartikel", 0.0,
          "Konjunktiv 'würde' + 'eigentlich' + 'schon'; heavily hedged agreement."),

    _item("H75", "Wir könnten ja mal einen Test machen.",
          _H, "modalpartikel", 0.25,
          "'Ja' (agreement-seeking) + 'mal'; pilot suggestion with no timeline or commitment."),
)

# ---------------------------------------------------------------------------
# SEPARABLE VERB CASES  (items H76–H90)
# ---------------------------------------------------------------------------

_SEPARABLE_VERB_ITEMS: tuple[HedgingItem, ...] = (
    _item("H76", "Ich sage zu.",
          _G, "separable_verb", 1.0,
          "Prefix 'zu-' reunified with 'sagen': zusagen = to commit. Present tense = genuine."),

    _item("H77", "Ich sage das zu.",
          _G, "separable_verb", 1.0,
          "Same as H76 with explicit object; unambiguous commitment."),

    _item("H78", "Ich würde da zusagen wollen.",
          _H, "separable_verb", 0.25,
          "'Zusagen' in nested Konjunktiv II (würde ... wollen); intent hedged away."),

    _item("H79", "Wir steigen ein.",
          _G, "separable_verb", 1.0,
          "'Einsteigen' (to board) in present tense; direct participation commitment."),

    _item("H80", "Wir könnten einsteigen.",
          _H, "separable_verb", 0.25,
          "'Könnte einsteigen' = Konjunktiv II on separable verb; hedged participation."),

    _item("H81", "Ich mache mit.",
          _G, "separable_verb", 1.0,
          "'Mitmachen' (to join/participate) in present tense; genuine."),

    _item("H82", "Ich würde gerne mitmachen.",
          _H, "separable_verb", 0.5,
          "Konjunktiv II 'würde' + 'gerne'; softer intent without commitment."),

    _item("H83", "Wir stimmen zu.",
          _G, "separable_verb", 1.0,
          "'Zustimmen' = to agree/approve; direct present tense = genuine commitment."),

    _item("H84", "Wir würden zustimmen, wenn die Konditionen stimmen.",
          _H, "separable_verb", 0.25,
          "Konjunktiv II 'würden' + explicit price/terms condition; conditional, not a close."),

    _item("H85", "Ich rufe morgen zurück.",
          _G, "separable_verb", 0.75,
          "'Zurückrufen' with named day ('morgen') = genuine callback commitment."),

    _item("H86", "Ich würde zurückrufen, aber ich bin nächste Woche im Urlaub.",
          _H, "separable_verb", 0.0,
          "Konjunktiv II + vacation objection; cancels callback signal entirely."),

    _item("H87", "Wir unterschreiben.",
          _G, "separable_verb", 1.0,
          "Present-tense 'unterschreiben' (to sign) without qualification; genuine."),

    _item("H88", "Wir könnten unterschreiben, wenn die AGBs angepasst werden.",
          _H, "separable_verb", 0.25,
          "Konjunktiv II 'könnten' + terms condition on AGB; hedged and conditional."),

    _item("H89", "Ich reiche das weiter.",
          _G, "separable_verb", 0.5,
          "'Weiterreichen' = to pass along; medium signal (champion escalating deal)."),

    _item("H90", "Ich leite das mal weiter.",
          _H, "separable_verb", 0.25,
          "'Mal' softens 'weiterleiten'; unclear priority, possible ghost signal."),
)

# ---------------------------------------------------------------------------
# DOUBLE HEDGES  (items H91–H100)
# ---------------------------------------------------------------------------

_DOUBLE_HEDGE_ITEMS: tuple[HedgingItem, ...] = (
    _item("H91", "Wir würden das mal prüfen wollen.",
          _H, "double_hedge", 0.0,
          "Konjunktiv 'würden' + 'mal' + 'wollen'; three hedges cancel any intent signal."),

    _item("H92", "Ich könnte das ja mal intern ansprechen.",
          _H, "double_hedge", 0.0,
          "Konjunktiv 'könnte' + 'ja' + 'mal'; champion intent triply hedged."),

    _item("H93", "Das wäre eigentlich schon mal etwas.",
          _H, "double_hedge", 0.0,
          "'Wäre' + 'eigentlich' + 'schon' + 'mal' = four hedges; maximum softening."),

    _item("H94", "Ich müsste halt mal schauen, was geht.",
          _H, "double_hedge", 0.0,
          "Konjunktiv 'müsste' + 'halt' + 'mal'; resigned vagueness, no action owner."),

    _item("H95", "Wir sollten das vielleicht mal besprechen.",
          _H, "double_hedge", 0.0,
          "'Sollten' + 'vielleicht' + 'mal'; suggestion with zero commitment weight."),

    _item("H96", "Das könnte eventuell schon passen.",
          _H, "double_hedge", 0.0,
          "Konjunktiv 'könnte' + 'eventuell' + 'schon' = triple hedge on potential fit."),

    _item("H97", "Ich würde das mal intern abklären müssen.",
          _H, "double_hedge", 0.0,
          "'Würde' + 'mal' + 'müssen' nested Konjunktiv; action fully unowned."),

    _item("H98", "Das wäre mal interessant zu sehen.",
          _H, "double_hedge", 0.0,
          "'Wäre' + 'mal' = hypothetical curiosity, not a buying signal."),

    _item("H99", "Wir könnten das ja mal angehen.",
          _H, "double_hedge", 0.0,
          "Konjunktiv 'könnten' + 'ja' (seeking approval) + 'mal'; vague initiative."),

    _item("H100", "Ich würde da eigentlich mal anrufen wollen.",
          _H, "double_hedge", 0.0,
          "'Würde' + 'eigentlich' + 'mal' + 'wollen'; four-layer hedge on callback intent."),
)

# ---------------------------------------------------------------------------
# CONDITIONAL GENUINE COMMITMENTS  (items H101–H110)
# ---------------------------------------------------------------------------

_CONDITIONAL_ITEMS: tuple[HedgingItem, ...] = (
    _item("H101", "Wenn wir uns auf den Preis einigen, unterschreiben wir sofort.",
          _G, "conditional", 0.75,
          "Genuine: condition is price negotiation (realistic); outcome is 'sofort' sign."),

    _item("H102", "Sobald das Budget freigegeben ist, machen wir weiter.",
          _G, "conditional", 0.75,
          "Temporal 'sobald' + known internal process; genuine forward commitment."),

    _item("H103", "Falls das technisch passt, sind wir dabei.",
          _G, "conditional", 0.75,
          "Tech-fit condition + 'dabei sein'; genuine interest gated on PoC outcome."),

    _item("H104", "Wenn das Demo stimmt, kaufen wir.",
          _G, "conditional", 0.75,
          "Demo condition + present-tense 'kaufen'; buyer has authority to commit."),

    _item("H105", "Nachdem wir das intern abgestimmt haben, geben wir grünes Licht.",
          _G, "conditional", 0.75,
          "Named process completion → 'grünes Licht' = budget/approval confirmed ahead."),

    _item("H106", "Wenn Sie uns DSGVO-Konformität nachweisen können, sind wir dabei.",
          _G, "conditional", 0.75,
          "Compliance condition + explicit commitment; procurement-ready signal."),

    _item("H107", "Sobald wir das Pilotresultat haben, entscheiden wir.",
          _G, "conditional", 0.5,
          "Pilot-gate condition; outcome uncertain but decision is promised."),

    _item("H108", "Falls die Integration mit unserem CRM klappt, kaufen wir direkt.",
          _G, "conditional", 0.75,
          "Tech-integration condition + 'direkt kaufen'; strong intent with one blocker."),

    _item("H109", "Wenn das Board zustimmt, starten wir Q4.",
          _G, "conditional", 0.5,
          "Board approval condition; champion has intent but limited authority."),

    _item("H110", "Sobald die Testphase positiv abgeschlossen ist, geben wir die Order frei.",
          _G, "conditional", 0.75,
          "'Order freigeben' = procurement term; genuine commitment gated on trial."),
)

# ---------------------------------------------------------------------------
# FALSE POSITIVES — polite Konjunktiv-II that is genuine  (items H111–H120)
# ---------------------------------------------------------------------------

_FALSE_POSITIVE_ITEMS: tuple[HedgingItem, ...] = (
    _item("H111", "Wäre es möglich, uns bis Freitag ein Angebot zu schicken?",
          _G, "false_positive", 0.75,
          "Polite Konjunktiv II (Wäre es möglich) = request form, NOT a hedge. "
          "Deadline + document request = strong intent signal."),

    _item("H112", "Könnten Sie uns einen Proof of Concept vorstellen?",
          _G, "false_positive", 0.75,
          "Polite 'könnten Sie' = request form; asking for PoC is a buying signal."),

    _item("H113", "Würden Sie uns eine Demo anbieten?",
          _G, "false_positive", 0.75,
          "Polite 'würden Sie' = polite invitation request; demo request = signal."),

    _item("H114", "Dürften wir das System erst eine Woche testen?",
          _G, "false_positive", 0.75,
          "Polite permission request for trial; trial request is a genuine buying step."),

    _item("H115", "Ich würde Sie bitten, das Angebot bis Montag zu schicken.",
          _G, "false_positive", 1.0,
          "'Ich würde bitten' = polite imperative; Montag deadline = strong urgency."),

    _item("H116", "Könnten Sie mir die Vertragsbedingungen zusenden?",
          _G, "false_positive", 1.0,
          "Contract terms request = deal-stage signal; polite 'könnten' is courtesy, not hedging."),

    _item("H117", "Wäre es denkbar, im Oktober zu starten?",
          _G, "false_positive", 0.75,
          "'Wäre es denkbar' = polite timeline proposal; named month = intent signal."),

    _item("H118", "Würden Sie uns Referenzkunden aus unserer Branche nennen können?",
          _G, "false_positive", 0.5,
          "Reference request = late-stage due diligence; 'würden ... können' is polite form."),

    _item("H119", "Könnten Sie das Angebot bitte schriftlich schicken?",
          _G, "false_positive", 1.0,
          "Written-offer request with 'bitte'; procurement-ready signal."),

    _item("H120", "Wäre ein Testmonat möglich, bevor wir uns binden?",
          _G, "false_positive", 0.75,
          "Trial-month request; 'bevor wir uns binden' reveals intent to eventually commit."),
)

# ---------------------------------------------------------------------------
# ADDITIONAL EDGE CASES  (items H121–H130)
# ---------------------------------------------------------------------------

_EDGE_CASES: tuple[HedgingItem, ...] = (
    _item("H121", "Interessant.",
          _H, "genuine", 0.25,
          "Single-word minimal response; weak interest signal with no commitment."),

    _item("H122", "Das ist definitiv auf unserer Evaluierungsliste.",
          _G, "genuine", 0.5,
          "Evaluation list = active procurement process; medium signal, not a close."),

    _item("H123", "Wir haben das schon länger auf dem Schirm.",
          _H, "modalpartikel", 0.25,
          "'Schon länger' = long-standing passive interest; no new urgency, low signal."),

    _item("H124", "Das klingt vielversprechend.",
          _H, "genuine", 0.25,
          "Positive evaluation adjective without any commitment or next-step signal."),

    _item("H125", "Ich bin grundsätzlich dafür.",
          _H, "modalpartikel", 0.25,
          "'Grundsätzlich' = in principle (but not in practice); weak signal."),

    _item("H126", "Wir beobachten den Markt aktiv.",
          _H, "genuine", 0.0,
          "Market observation ≠ purchase readiness; neutral competitive intelligence."),

    _item("H127", "Ich höre mir das gerne an.",
          _H, "genuine", 0.25,
          "Willingness to listen ≠ intent to buy; weak signal."),

    _item("H128", "Das würde uns schon gefallen.",
          _H, "konjunktiv_ii", 0.25,
          "Konjunktiv 'würde gefallen' expresses desire not decision; hedged."),

    _item("H129", "Ich buche direkt, schicken Sie den Link.",
          _G, "genuine", 1.0,
          "Present-tense booking + self-service link request; strong urgency signal."),

    _item("H130", "Nächsten Freitag haben wir eine Entscheidung für Sie.",
          _G, "genuine", 0.75,
          "Named date + explicit decision promise; champion committed to timeline."),
)


# ---------------------------------------------------------------------------
# Public registry
# ---------------------------------------------------------------------------

_ALL_ITEMS: tuple[HedgingItem, ...] = (
    _GENUINE_ITEMS
    + _KONJUNKTIV_II_ITEMS
    + _MODALPARTIKEL_ITEMS
    + _SEPARABLE_VERB_ITEMS
    + _DOUBLE_HEDGE_ITEMS
    + _CONDITIONAL_ITEMS
    + _FALSE_POSITIVE_ITEMS
    + _EDGE_CASES
)

ITEMS: tuple[HedgingItem, ...] = _ALL_ITEMS
GENUINE: tuple[HedgingItem, ...] = tuple(
    i for i in ITEMS if i.label == "genuine_commitment"
)
HEDGED: tuple[HedgingItem, ...] = tuple(
    i for i in ITEMS if i.label == "hedged_noncommitment"
)
