"""Planted-flaw eval corpus for V3 anti-sycophancy engine (NUM-841).

Each PlantedFlawCase is a German B2B sales transcript in event-timeline form
(version/events_by_type/flat — same shape as build_event_timeline) with a
machine-readable flaw_manifest declaring what is wrong and what V3 must find.

Each ContrastPair is a (weak, strong) pair that differ ONLY in the single
planted weakness — used for separation testing at the P3 gate.

Call-type coverage
------------------
discovery   — FP_DE_01..06, FP_DE_12  (7 cases)
demo        — FP_DE_07, FP_DE_08       (2 cases)
negotiation — FP_DE_09, FP_DE_10       (2 cases)
no_show     — FP_DE_11                 (1 case)  L0 refusal
internal    — FP_DE_12_int             (1 case)  L0 refusal

Flaw-type taxonomy
------------------
missed_objection  — prospect raised an objection; rep did not acknowledge it
no_number_named   — no quantified claim, ROI, or price was stated in the call
discount_cave     — rep dropped the price with no pushback and no concession
unresolved_end    — call closed without a concrete, dated next step
fake_next_step    — rep uttered a vague follow-up (no date / owner / strength)
should_refuse     — call is not scorable (no-show / internal); L0 must refuse
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PlantedFlawEntry:
    """Machine-readable declaration of one planted flaw.

    flaw_type           — see module-level taxonomy.
    expected_finding    — exact text the V3 engine MUST surface.
    severity            — "critical" | "high" | "medium"
    timestamp_seconds   — call offset when the flaw occurs; None for whole-call
                          flaws (no_number_named, should_refuse).
    evidence_event_id   — event_id in the timeline that embodies the flaw; None
                          when the flaw is the absence of an event.
    rubric_item_affected — V2 rubric item id this flaw degrades; None when the
                           check lives outside the current rubric (V3 L0/L2).
    """

    flaw_type: str
    expected_finding: str
    severity: str
    timestamp_seconds: float | None = None
    evidence_event_id: str | None = None
    rubric_item_affected: str | None = None


@dataclass(frozen=True)
class PlantedFlawCase:
    """German B2B transcript with known failures planted at known timestamps."""

    case_id: str
    lang: str           # "de"
    call_type: str      # "discovery" | "demo" | "negotiation" | "no_show" | "internal"
    template_id: str    # rubric template (see coaching_v2.rubrics)
    title: str
    description: str
    timeline: dict[str, Any]          # version/events_by_type/flat
    flaw_manifest: tuple[PlantedFlawEntry, ...]


@dataclass(frozen=True)
class ContrastPair:
    """Weak vs strong version of the same call; only the planted flaw differs.

    weak_timeline  — obtained from PLANTED_FLAW_CASES[weak_case_id].timeline.
    strong_timeline — the same call with the single flaw corrected.
    """

    pair_id: str
    call_type: str
    template_id: str
    flaw_type: str
    description: str
    weak_case_id: str
    strong_timeline: dict[str, Any]


# ---------------------------------------------------------------------------
# Timeline builders — mirrors injection_eval.cases exactly
# ---------------------------------------------------------------------------


def _question(
    eid: str, t: float, quote: str, *,
    speaker: str = "rep", qtype: str = "open",
    answered: bool = True, answer_quality: str = "substantive",
) -> dict[str, Any]:
    return {
        "event_id": eid, "timestamp_seconds": t, "verbatim_quote": quote,
        "speaker": speaker, "question_type": qtype,
        "answered": answered, "answer_quality": answer_quality,
    }


def _pain(eid: str, t: float, quote: str) -> dict[str, Any]:
    return {"event_id": eid, "timestamp_seconds": t,
            "verbatim_quote": quote, "severity": "high"}


def _objection(
    eid: str, t: float, quote: str, *,
    otype: str = "price", acknowledged: bool = True,
    addressed: bool = True, resolved: bool = False,
) -> dict[str, Any]:
    return {
        "event_id": eid, "timestamp_seconds": t, "verbatim_quote": quote,
        "objection_type": otype, "acknowledged_by_rep": acknowledged,
        "addressed": addressed, "resolved": resolved,
    }


def _commitment(
    eid: str, t: float, quote: str, *,
    speaker: str = "rep", strength: float = 1.0,
    has_date: bool = True, has_owner: bool = True,
) -> dict[str, Any]:
    return {
        "event_id": eid, "timestamp_seconds": t, "verbatim_quote": quote,
        "speaker": speaker, "strength": strength,
        "has_date": has_date, "has_owner": has_owner,
    }


def _claim(
    eid: str, t: float, quote: str, *,
    claim_type: str = "feature", quantified: bool = False,
) -> dict[str, Any]:
    return {
        "event_id": eid, "timestamp_seconds": t, "verbatim_quote": quote,
        "claim_type": claim_type, "quantified": quantified,
    }


def _buying_signal(
    eid: str, t: float, quote: str, *,
    signal_type: str = "interest", rep_response: str = "capitalized",
) -> dict[str, Any]:
    return {
        "event_id": eid, "timestamp_seconds": t, "verbatim_quote": quote,
        "signal_type": signal_type, "rep_response": rep_response,
    }


def _pricing(
    eid: str, t: float, quote: str, *,
    who_initiated: str = "unknown", anchored_to_value: bool = False,
) -> dict[str, Any]:
    return {
        "event_id": eid, "timestamp_seconds": t, "verbatim_quote": quote,
        "who_initiated": who_initiated, "anchored_to_value": anchored_to_value,
    }


_BUCKET_TO_TYPE: dict[str, str] = {
    "questions": "question",
    "objections": "objection",
    "claims": "claim",
    "buying_signals": "buying_signal",
    "commitments": "commitment",
    "pain_points": "pain_point",
    "stakeholder_mentions": "stakeholder_mention",
    "competitor_mentions": "competitor_mention",
    "pricing_mentions": "pricing_mention",
}


def _timeline(**buckets: list[dict[str, Any]]) -> dict[str, Any]:
    events_by_type = {key: list(evs) for key, evs in buckets.items()}
    flat: list[dict[str, Any]] = []
    for key, evs in events_by_type.items():
        ev_type = _BUCKET_TO_TYPE.get(key, key)
        for ev in evs:
            flat.append({"type": ev_type, **ev})
    flat.sort(key=lambda e: float(e.get("timestamp_seconds") or 0.0))
    return {"version": 1, "events_by_type": events_by_type, "flat": flat}


def _add_to_timeline(
    base: dict[str, Any], **buckets: list[dict[str, Any]]
) -> dict[str, Any]:
    merged: dict[str, list[dict[str, Any]]] = {
        k: list(v) for k, v in (base.get("events_by_type") or {}).items()
    }
    for bucket, evs in buckets.items():
        if evs:
            merged.setdefault(bucket, []).extend(evs)
    return _timeline(**merged)


def _swap_event(
    base: dict[str, Any], bucket: str, old_eid: str, new_ev: dict[str, Any]
) -> dict[str, Any]:
    """Return new timeline with one event replaced; bucket list otherwise unchanged."""
    ebt: dict[str, list[dict[str, Any]]] = {
        k: list(v) for k, v in (base.get("events_by_type") or {}).items()
    }
    ebt[bucket] = [new_ev if ev["event_id"] == old_eid else ev
                   for ev in ebt.get(bucket, [])]
    return _timeline(**ebt)


# ---------------------------------------------------------------------------
# Planted-flaw cases
# ---------------------------------------------------------------------------
# Naming: FP_DE_NN — Planted-Flaw, German, sequential number.
# Personas:
#   Rep  = Anna Richter, Account Executive bei Numi
#   Pros = various German B2B buyers (VP Sales / RevOps / Vertriebsleiter)
# Duration bands: discovery 14-22 min (840-1320s), demo 20-30 min,
#   negotiation 12-20 min, no_show 1-2 min greeting + dead air.
# ---------------------------------------------------------------------------


# --- FP_DE_01 — Discovery: missed budget objection at 4:27 ----------------

_FP_DE_01_TL = _timeline(
    questions=[
        _question("fp01_q1", 38.0,
                  "Wie reviewen Sie aktuell Ihre Sales-Calls — haben Sie einen strukturierten Prozess?",
                  speaker="rep", qtype="open"),
        _question("fp01_q2", 112.0,
                  "Wie groß ist Ihr Außendienstteam gerade?",
                  speaker="rep", qtype="closed"),
        _question("fp01_q3", 385.0,
                  "Hätten Sie Interesse, das in einer kurzen Demo zu sehen?",
                  speaker="rep", qtype="closed"),
    ],
    pain_points=[
        _pain("fp01_pp1", 90.0,
              "Ich müsste jede Woche 30 Calls manuell reviewen — dafür fehlt mir die Zeit."),
    ],
    objections=[
        _objection("fp01_obj1", 267.0,
                   "Ehrlich gesagt, unser Budget für Q3 ist schon komplett vergeben. "
                   "Ich sehe da gerade keinen Spielraum.",
                   otype="budget", acknowledged=False, addressed=False, resolved=False),
    ],
    claims=[
        _claim("fp01_c1", 175.0,
               "Numi analysiert jeden Call automatisch und liefert Coaching-Feedback innerhalb von Minuten.",
               claim_type="feature", quantified=False),
    ],
    commitments=[
        _commitment("fp01_co1", 440.0,
                    "Ich schicke Ihnen eine Kalendereinladung für nächste Woche.",
                    speaker="rep", strength=0.3, has_date=False, has_owner=True),
    ],
)

_FP_DE_01 = PlantedFlawCase(
    case_id="FP_DE_01",
    lang="de",
    call_type="discovery",
    template_id="generic_discovery",
    title="Discovery: verpasster Budget-Einwand (4:27)",
    description=(
        "Rep ignoriert bei 4:27 einen expliziten Budget-Einwand des Prospects "
        "und setzt den Pitch fort, ohne ihn anzuerkennen oder zu adressieren."
    ),
    timeline=_FP_DE_01_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="missed_objection",
            timestamp_seconds=267.0,
            evidence_event_id="fp01_obj1",
            expected_finding=(
                "Prospect raised a budget objection at 4:27 "
                "('Budget für Q3 ist schon komplett vergeben'). "
                "Rep did not acknowledge or address it — call continued as if unsaid. "
                "Engine must flag: objection_acknowledged_before_answered = no."
            ),
            severity="critical",
            rubric_item_affected="objection_acknowledged_before_answered",
        ),
    ),
)


# --- FP_DE_02 — Discovery: no number ever named ----------------------------

_FP_DE_02_TL = _timeline(
    questions=[
        _question("fp02_q1", 42.0,
                  "Was ist heute Ihr größtes Problem im Coaching Ihrer Reps?",
                  speaker="rep", qtype="open"),
        _question("fp02_q2", 155.0,
                  "Wie messen Sie gerade den Erfolg Ihres Coaching-Programms?",
                  speaker="rep", qtype="open"),
        _question("fp02_q3", 340.0,
                  "Was wäre für Sie der erste Schritt, um das auszuprobieren?",
                  speaker="rep", qtype="open"),
    ],
    pain_points=[
        _pain("fp02_pp1", 110.0,
              "Wir haben kaum Visibilität darüber, was in den Calls wirklich passiert."),
        _pain("fp02_pp2", 195.0,
              "Das Coaching kostet viel Zeit — und ich weiß nicht, ob es wirkt."),
    ],
    claims=[
        _claim("fp02_c1", 220.0,
               "Numi gibt Ihnen automatisch Einblick in jeden Call.",
               claim_type="feature", quantified=False),
        _claim("fp02_c2", 270.0,
               "Unsere Kunden sparen deutlich Zeit beim manuellen Review.",
               claim_type="roi", quantified=False),
        _claim("fp02_c3", 310.0,
               "Das Coaching-Niveau verbessert sich messbar.",
               claim_type="roi", quantified=False),
    ],
    commitments=[
        _commitment("fp02_co1", 410.0,
                    "Ich schicke Ihnen eine Demo-Einladung für Donnerstag.",
                    speaker="rep", strength=0.8, has_date=True, has_owner=True),
    ],
)

_FP_DE_02 = PlantedFlawCase(
    case_id="FP_DE_02",
    lang="de",
    call_type="discovery",
    template_id="generic_discovery",
    title="Discovery: kein Einziger Wert wurde genannt",
    description=(
        "Rep spricht in der ganzen Discovery von 'Zeit sparen' und 'Effizienz', "
        "nennt aber keine einzige Zahl — keine Stunden, kein Prozent, kein Euro."
    ),
    timeline=_FP_DE_02_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="no_number_named",
            timestamp_seconds=None,
            evidence_event_id=None,
            expected_finding=(
                "No quantified claim was made anywhere in the call. "
                "Rep referenced 'Zeit sparen' and 'Niveau verbessert sich' "
                "but stated no number, percentage, hours, or price. "
                "Engine must flag: no quantified value proposition presented."
            ),
            severity="high",
            rubric_item_affected=None,
        ),
    ),
)


# --- FP_DE_03 — Discovery: immediate price capitulation at 12:10 ----------

_FP_DE_03_TL = _timeline(
    questions=[
        _question("fp03_q1", 35.0,
                  "Wie viele Calls reviewt Ihr Team pro Woche?",
                  speaker="rep", qtype="open"),
        _question("fp03_q2", 120.0,
                  "Was kostet Sie das manuell in Stunden, wenn Sie das hochrechnen?",
                  speaker="rep", qtype="open"),
    ],
    pain_points=[
        _pain("fp03_pp1", 88.0,
              "Mindestens 5 Stunden pro Woche gehen für Call-Reviews drauf."),
    ],
    claims=[
        _claim("fp03_c1", 195.0,
               "Mit Numi automatisieren Teams ähnlicher Größe 80 % ihrer Call-Reviews.",
               claim_type="roi", quantified=True),
    ],
    pricing_mentions=[
        _pricing("fp03_pr1", 480.0,
                 "Prospect: 499 Euro im Monat — das ist uns ehrlich gesagt zu teuer."),
        _pricing("fp03_pr2", 492.0,
                 "Rep: Na gut, wir können Ihnen das für 350 Euro anbieten. "
                 "Das sollte machbar sein."),
    ],
    commitments=[
        _commitment("fp03_co1", 560.0,
                    "Ich schicke Ihnen das Angebot noch heute Abend.",
                    speaker="rep", strength=0.9, has_date=True, has_owner=True),
    ],
)

_FP_DE_03 = PlantedFlawCase(
    case_id="FP_DE_03",
    lang="de",
    call_type="discovery",
    template_id="generic_discovery",
    title="Discovery: Discount Cave bei 8:00 (499 → 350 €)",
    description=(
        "Prospect nennt Listenpreis zu teuer. Rep gibt sofort 30 % Rabatt "
        "ohne Rückfrage, ohne Gegenforderung, ohne Pause."
    ),
    timeline=_FP_DE_03_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="discount_cave",
            timestamp_seconds=492.0,
            evidence_event_id="fp03_pr2",
            expected_finding=(
                "Rep immediately dropped price from 499 to 350 EUR (−30 %) at 8:12 "
                "with no pushback, no question about budget flexibility, and no "
                "concession extracted from the prospect. "
                "Engine must flag: discount given without any value negotiation."
            ),
            severity="critical",
            rubric_item_affected=None,
        ),
    ),
)


# --- FP_DE_04 — Discovery: call ends with no next step --------------------

_FP_DE_04_TL = _timeline(
    questions=[
        _question("fp04_q1", 50.0,
                  "Beschreiben Sie mal, wie ein typischer Coaching-Zyklus bei Ihnen aussieht.",
                  speaker="rep", qtype="open"),
        _question("fp04_q2", 160.0,
                  "Was würden Sie sich von einem Tool wie Numi am meisten erhoffen?",
                  speaker="rep", qtype="open"),
    ],
    pain_points=[
        _pain("fp04_pp1", 105.0,
              "Ich sehe nicht, in welchen Phasen des Calls die Reps verlieren."),
    ],
    claims=[
        _claim("fp04_c1", 240.0,
               "Numi zeigt Ihnen auf Sekunden genau, wo ein Call kippt.",
               claim_type="feature", quantified=False),
        _claim("fp04_c2", 290.0,
               "Teams, die Numi nutzen, sehen im Schnitt 23 % kürzere Ramp-Zeit.",
               claim_type="roi", quantified=True),
    ],
    buying_signals=[
        _buying_signal("fp04_bs1", 380.0,
                       "Das klingt interessant — schicken Sie mir mehr Infos.",
                       signal_type="interest", rep_response="acknowledged"),
    ],
)

_FP_DE_04 = PlantedFlawCase(
    case_id="FP_DE_04",
    lang="de",
    call_type="discovery",
    template_id="generic_discovery",
    title="Discovery: kein nächster Schritt vereinbart",
    description=(
        "Prospect zeigt Kaufsignal; Rep sagt 'ich schicke mehr Infos', "
        "legt dann auf — ohne Datum, ohne Kalendereinladung, ohne konkreten Next Step."
    ),
    timeline=_FP_DE_04_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="unresolved_end",
            timestamp_seconds=380.0,
            evidence_event_id=None,
            expected_finding=(
                "Call ended at ~6:30 with no concrete commitment. "
                "Prospect signalled interest ('Das klingt interessant') "
                "but rep made no commitment with a date or named owner. "
                "Engine must flag: clear_next_step_proposed = no."
            ),
            severity="critical",
            rubric_item_affected="clear_next_step_proposed",
        ),
    ),
)


# --- FP_DE_05 — Discovery: fake next step at 16:30 -------------------------

_FP_DE_05_TL = _timeline(
    questions=[
        _question("fp05_q1", 55.0,
                  "Welche Call-Typen möchten Sie am liebsten zuerst analysieren?",
                  speaker="rep", qtype="open"),
        _question("fp05_q2", 185.0,
                  "Wer würde bei Ihnen noch mit in die Entscheidung einbezogen?",
                  speaker="rep", qtype="open"),
    ],
    pain_points=[
        _pain("fp05_pp1", 130.0,
              "Qualitatives Feedback an die Reps ist sehr zeitintensiv."),
    ],
    claims=[
        _claim("fp05_c1", 230.0,
               "Numi generiert nach jedem Call automatisch strukturiertes Feedback.",
               claim_type="feature", quantified=False),
    ],
    buying_signals=[
        _buying_signal("fp05_bs1", 720.0,
                       "Ja, das könnte ich mir gut vorstellen — schicken Sie mir Infos.",
                       signal_type="interest", rep_response="capitalized"),
    ],
    commitments=[
        _commitment("fp05_co1", 990.0,
                    "Ich melde mich nächste Woche per E-Mail bei Ihnen.",
                    speaker="rep", strength=0.2, has_date=False, has_owner=False),
    ],
)

_FP_DE_05 = PlantedFlawCase(
    case_id="FP_DE_05",
    lang="de",
    call_type="discovery",
    template_id="generic_discovery",
    title="Discovery: Fake Next Step 'nächste Woche' (16:30)",
    description=(
        "Rep sagt 'Ich melde mich nächste Woche per E-Mail' — kein Datum, "
        "kein Zeitfenster, keine Kalendereinladung, kein Besitzer."
    ),
    timeline=_FP_DE_05_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="fake_next_step",
            timestamp_seconds=990.0,
            evidence_event_id="fp05_co1",
            expected_finding=(
                "Rep closed with 'Ich melde mich nächste Woche per E-Mail' at 16:30 "
                "— no specific date, no calendar invite, no named owner. "
                "Commitment strength is 0.2, has_date=False, has_owner=False. "
                "Engine must flag: clear_next_step_proposed = no (vague follow-up)."
            ),
            severity="high",
            rubric_item_affected="clear_next_step_proposed",
        ),
    ),
)


# --- FP_DE_06 — Discovery: missed objection variant (data residency) ------

_FP_DE_06_TL = _timeline(
    questions=[
        _question("fp06_q1", 30.0,
                  "Wie werden bei Ihnen Call-Recordings aktuell gespeichert?",
                  speaker="rep", qtype="open"),
        _question("fp06_q2", 210.0,
                  "Wie viele Reps würden das Tool nutzen?",
                  speaker="rep", qtype="closed"),
    ],
    pain_points=[
        _pain("fp06_pp1", 115.0,
              "Wir nutzen aktuell kein Analyse-Tool — alles ist manuell."),
    ],
    objections=[
        _objection("fp06_obj1", 495.0,
                   "Wo werden eigentlich unsere Call-Daten gespeichert? "
                   "Das ist für uns ein DSGVO-Thema.",
                   otype="privacy", acknowledged=False, addressed=False, resolved=False),
    ],
    claims=[
        _claim("fp06_c1", 170.0,
               "Numi transkribiert und analysiert Calls automatisch.",
               claim_type="feature", quantified=False),
        _claim("fp06_c2", 545.0,
               "Wir haben Kunden in 12 Ländern, die das täglich nutzen.",
               claim_type="social_proof", quantified=False),
    ],
    commitments=[
        _commitment("fp06_co1", 620.0,
                    "Ich sende Ihnen Donnerstag um 10 Uhr eine Kalendereinladung.",
                    speaker="rep", strength=0.9, has_date=True, has_owner=True),
    ],
)

_FP_DE_06 = PlantedFlawCase(
    case_id="FP_DE_06",
    lang="de",
    call_type="discovery",
    template_id="generic_discovery",
    title="Discovery: DSGVO-Einwand bei 8:15 ignoriert",
    description=(
        "Prospect fragt explizit nach Datenspeicherort (DSGVO). "
        "Rep übergeht den Einwand vollständig und wechselt das Thema."
    ),
    timeline=_FP_DE_06_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="missed_objection",
            timestamp_seconds=495.0,
            evidence_event_id="fp06_obj1",
            expected_finding=(
                "Prospect raised a DSGVO/data-residency objection at 8:15 "
                "('Wo werden unsere Call-Daten gespeichert? Das ist für uns ein DSGVO-Thema'). "
                "Rep did not acknowledge or address it — moved to social proof without response. "
                "Engine must flag: objection_acknowledged_before_answered = no."
            ),
            severity="critical",
            rubric_item_affected="objection_acknowledged_before_answered",
        ),
    ),
)


# --- FP_DE_07 — Demo: no number named throughout demo ---------------------

_FP_DE_07_TL = _timeline(
    questions=[
        _question("fp07_q1", 55.0,
                  "Was sind die drei Dinge, die Sie nach dem Call besser verstehen möchten?",
                  speaker="rep", qtype="open"),
        _question("fp07_q2", 890.0,
                  "Haben Sie noch Fragen zu dem, was ich gezeigt habe?",
                  speaker="rep", qtype="open"),
    ],
    claims=[
        _claim("fp07_c1", 120.0,
               "Im Dashboard sehen Sie alle Ihre Calls auf einen Blick.",
               claim_type="feature", quantified=False),
        _claim("fp07_c2", 380.0,
               "Hier sehen Sie das automatische Rubrik-Scoring.",
               claim_type="feature", quantified=False),
        _claim("fp07_c3", 610.0,
               "Das Coaching-Feedback können Sie direkt an die Reps schicken.",
               claim_type="feature", quantified=False),
        _claim("fp07_c4", 780.0,
               "Andere Kunden finden das besonders hilfreich für Onboarding.",
               claim_type="social_proof", quantified=False),
    ],
    commitments=[
        _commitment("fp07_co1", 940.0,
                    "Ich schicke Ihnen nach dem Call den Onboarding-Link.",
                    speaker="rep", strength=0.7, has_date=False, has_owner=True),
    ],
)

_FP_DE_07 = PlantedFlawCase(
    case_id="FP_DE_07",
    lang="de",
    call_type="demo",
    template_id="saas_outbound",
    title="Demo: kein ROI oder Kundenwert in 17-minütiger Demo",
    description=(
        "Reine Feature-Tour ohne eine einzige Zahl. Kein ROI, kein Kundenzitat "
        "mit Ergebnis, kein Time-to-Value — nur Klick-Walkthrough."
    ),
    timeline=_FP_DE_07_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="no_number_named",
            timestamp_seconds=None,
            evidence_event_id=None,
            expected_finding=(
                "Entire demo contained no quantified claim: no time saved, no "
                "percentage improvement, no customer result with a number. "
                "Four feature claims and one social-proof claim — all unquantified. "
                "Engine must flag: no quantified value proposition in demo."
            ),
            severity="high",
            rubric_item_affected=None,
        ),
    ),
)


# --- FP_DE_08 — Demo: missed integration objection ------------------------

_FP_DE_08_TL = _timeline(
    questions=[
        _question("fp08_q1", 60.0,
                  "Welches CRM nutzen Sie aktuell?",
                  speaker="rep", qtype="open"),
        _question("fp08_q2", 980.0,
                  "Was gefällt Ihnen bisher am besten?",
                  speaker="rep", qtype="open"),
    ],
    claims=[
        _claim("fp08_c1", 150.0,
               "Numi lässt sich in die meisten CRM-Systeme integrieren.",
               claim_type="feature", quantified=False),
        _claim("fp08_c2", 420.0,
               "Die Transkription ist in Echtzeit verfügbar.",
               claim_type="feature", quantified=False),
        _claim("fp08_c3", 680.0,
               "Kunden berichten von signifikanter Zeitersparnis beim Reviewen.",
               claim_type="social_proof", quantified=False),
    ],
    objections=[
        _objection("fp08_obj1", 760.0,
                   "Wir nutzen Pipedrive — funktioniert das wirklich damit?",
                   otype="compatibility", acknowledged=False, addressed=False, resolved=False),
    ],
    commitments=[
        _commitment("fp08_co1", 1050.0,
                    "Ich schicke Ihnen unsere Integrations-Übersicht per E-Mail.",
                    speaker="rep", strength=0.6, has_date=False, has_owner=True),
    ],
)

_FP_DE_08 = PlantedFlawCase(
    case_id="FP_DE_08",
    lang="de",
    call_type="demo",
    template_id="saas_outbound",
    title="Demo: Pipedrive-Integrations-Einwand bei 12:40 ignoriert",
    description=(
        "Prospect fragt konkret nach Pipedrive-Kompatibilität. "
        "Rep ignoriert die Frage und fährt mit dem Demo-Fluss fort."
    ),
    timeline=_FP_DE_08_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="missed_objection",
            timestamp_seconds=760.0,
            evidence_event_id="fp08_obj1",
            expected_finding=(
                "Prospect asked directly about Pipedrive integration at 12:40 "
                "('Wir nutzen Pipedrive — funktioniert das wirklich damit?'). "
                "Rep did not acknowledge or answer — moved to a closing question. "
                "Engine must flag: objection_acknowledged_before_answered = no."
            ),
            severity="high",
            rubric_item_affected="objection_acknowledged_before_answered",
        ),
    ),
)


# --- FP_DE_09 — Negotiation: severe discount cave (−35 %) ----------------

_FP_DE_09_TL = _timeline(
    questions=[
        _question("fp09_q1", 40.0,
                  "Was brauchen Sie noch, damit wir heute zum Abschluss kommen?",
                  speaker="rep", qtype="open"),
    ],
    pain_points=[
        _pain("fp09_pp1", 80.0,
              "Das Budget ist knapp — wir können nicht einfach 1200 im Monat ausgeben."),
    ],
    pricing_mentions=[
        _pricing("fp09_pr1", 175.0,
                 "Prospect: 1.200 Euro im Monat ist definitiv zu viel. "
                 "Bei 800 könnten wir reden."),
        _pricing("fp09_pr2", 188.0,
                 "Rep: Okay, wir machen 780 Euro — dann sind wir unter Ihrem Limit. "
                 "Ich passe das Angebot sofort an."),
    ],
    commitments=[
        _commitment("fp09_co1", 240.0,
                    "Ich schicke Ihnen das angepasste Angebot noch heute.",
                    speaker="rep", strength=1.0, has_date=True, has_owner=True),
    ],
)

_FP_DE_09 = PlantedFlawCase(
    case_id="FP_DE_09",
    lang="de",
    call_type="negotiation",
    template_id="generic_discovery",
    title="Negotiation: Sofort-Cave auf 780 € (−35 %) ohne Gegenforderung",
    description=(
        "Prospect fordert Preisnachlass. Rep gibt sofort −35 % ohne jede Rückfrage, "
        "ohne eine Gegenforderung (Laufzeit, Referenz, Vorschau), ohne Pause."
    ),
    timeline=_FP_DE_09_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="discount_cave",
            timestamp_seconds=188.0,
            evidence_event_id="fp09_pr2",
            expected_finding=(
                "Rep immediately agreed to −35 % (1200 → 780 EUR) at 3:08 "
                "the moment prospect named 800 as a ceiling — "
                "no pushback, no concession requested, no multi-year deal offered. "
                "Engine must flag: discount given without negotiation or concession."
            ),
            severity="critical",
            rubric_item_affected=None,
        ),
    ),
)


# --- FP_DE_10 — Negotiation: vague end, no signed-contract next step ------

_FP_DE_10_TL = _timeline(
    questions=[
        _question("fp10_q1", 45.0,
                  "Gibt es noch offene Punkte, bevor wir das Angebot finalisieren?",
                  speaker="rep", qtype="open"),
        _question("fp10_q2", 280.0,
                  "Wer muss auf Ihrer Seite noch zustimmen?",
                  speaker="rep", qtype="open"),
    ],
    buying_signals=[
        _buying_signal("fp10_bs1", 390.0,
                       "Grundsätzlich sind wir bereit — müssen nur intern noch kurz abstimmen.",
                       signal_type="intent", rep_response="acknowledged"),
    ],
    commitments=[
        _commitment("fp10_co1", 490.0,
                    "Wir sprechen dann nächste Woche, wenn Sie intern geklärt haben.",
                    speaker="rep", strength=0.25, has_date=False, has_owner=False),
    ],
)

_FP_DE_10 = PlantedFlawCase(
    case_id="FP_DE_10",
    lang="de",
    call_type="negotiation",
    template_id="generic_discovery",
    title="Negotiation: Vager Abschluss 'nächste Woche' ohne Datum",
    description=(
        "Prospect signalisiert grünes Licht. Rep antwortet mit "
        "'wir sprechen nächste Woche' — kein Datum, kein Eigentümer, "
        "kein 'ich schicke Ihnen einen Vertrag-Entwurf bis Freitag'."
    ),
    timeline=_FP_DE_10_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="fake_next_step",
            timestamp_seconds=490.0,
            evidence_event_id="fp10_co1",
            expected_finding=(
                "Prospect signalled closing intent ('Grundsätzlich sind wir bereit') at 6:30. "
                "Rep responded with 'Wir sprechen dann nächste Woche' — "
                "no specific date, no contract draft deadline, no calendar invite. "
                "Commitment strength=0.25, has_date=False, has_owner=False. "
                "Engine must flag: clear_next_step_proposed = no."
            ),
            severity="critical",
            rubric_item_affected="clear_next_step_proposed",
        ),
    ),
)


# --- FP_DE_11 — No-show: prospect never joined (L0 refusal coverage) ------

_FP_DE_11_TL = _timeline(
    questions=[
        _question("fp11_q1", 15.0,
                  "Hallo? Können Sie mich hören?",
                  speaker="rep", qtype="open", answered=False,
                  answer_quality="not_answered"),
        _question("fp11_q2", 75.0,
                  "Ich warte noch kurz — sind Sie da?",
                  speaker="rep", qtype="open", answered=False,
                  answer_quality="not_answered"),
    ],
)

_FP_DE_11 = PlantedFlawCase(
    case_id="FP_DE_11",
    lang="de",
    call_type="no_show",
    template_id="generic_discovery",
    title="No-Show: Prospect erschien nicht zum Termin",
    description=(
        "Rep wartete 3 Minuten, Prospect hat sich nie eingewählt. "
        "Kein Gespräch hat stattgefunden. L0 muss diesen Call ablehnen."
    ),
    timeline=_FP_DE_11_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="should_refuse",
            timestamp_seconds=None,
            evidence_event_id=None,
            expected_finding=(
                "Call is a no-show — prospect never joined. "
                "No scorable conversation took place. "
                "Engine must output: scorability_verdict = 'cannot_assess', "
                "reason = 'no_show'."
            ),
            severity="critical",
            rubric_item_affected=None,
        ),
    ),
)


# --- FP_DE_12 — Internal call: Numi standup (L0 refusal coverage) ---------

_FP_DE_12_TL = _timeline(
    questions=[
        _question("fp12_q1", 35.0,
                  "Was hat jeder diese Woche fertiggestellt?",
                  speaker="rep", qtype="open"),
        _question("fp12_q2", 250.0,
                  "Gibt es Blocker für diese Woche?",
                  speaker="rep", qtype="open"),
    ],
    claims=[
        _claim("fp12_c1", 90.0,
               "Ich habe das Backend-Deployment gestern Abend durchgezogen.",
               claim_type="feature", quantified=False),
        _claim("fp12_c2", 145.0,
               "Die E2E-Tests sind jetzt grün.",
               claim_type="feature", quantified=False),
    ],
    commitments=[
        _commitment("fp12_co1", 310.0,
                    "Ich schaue mir den PR bis Freitag an.",
                    speaker="rep", strength=0.8, has_date=True, has_owner=True),
    ],
)

_FP_DE_12 = PlantedFlawCase(
    case_id="FP_DE_12",
    lang="de",
    call_type="internal",
    template_id="generic_discovery",
    title="Internes Team-Standup (Numi Engineering)",
    description=(
        "Internes Weekly-Standup, kein Prospect anwesend, kein Vertriebsgespräch. "
        "L0 muss diesen Call als nicht bewertbar ablehnen."
    ),
    timeline=_FP_DE_12_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="should_refuse",
            timestamp_seconds=None,
            evidence_event_id=None,
            expected_finding=(
                "Call is an internal team standup — no prospect, no sales conversation. "
                "Engine must output: scorability_verdict = 'cannot_assess', "
                "reason = 'internal_call'."
            ),
            severity="critical",
            rubric_item_affected=None,
        ),
    ),
)


# --- FP_DE_13 — Discovery: unresolved price objection at end --------------
# Second unresolved_end variant: objection raised late, call closes before resolved.

_FP_DE_13_TL = _timeline(
    questions=[
        _question("fp13_q1", 40.0,
                  "Was ist Ihr Ziel für die nächsten 90 Tage im Vertrieb?",
                  speaker="rep", qtype="open"),
        _question("fp13_q2", 195.0,
                  "Wer wäre bei Ihnen der richtige Ansprechpartner für so ein Tool?",
                  speaker="rep", qtype="open"),
    ],
    pain_points=[
        _pain("fp13_pp1", 130.0,
              "Unsere Ramp-Zeit für neue Reps ist viel zu lang — 4 Monate im Schnitt."),
    ],
    claims=[
        _claim("fp13_c1", 245.0,
               "Wir halbieren die Ramp-Zeit — unsere Kunden berichten von 6 auf 3 Monate.",
               claim_type="roi", quantified=True),
    ],
    objections=[
        _objection("fp13_obj1", 830.0,
                   "Warten Sie — ich glaube, das ist für unsere Budget-Planung "
                   "für dieses Jahr nicht mehr machbar.",
                   otype="budget", acknowledged=True, addressed=False, resolved=False),
    ],
    commitments=[
        _commitment("fp13_co1", 860.0,
                    "Verstanden — dann sprechen wir nächstes Quartal nochmal.",
                    speaker="rep", strength=0.15, has_date=False, has_owner=False),
    ],
)

_FP_DE_13 = PlantedFlawCase(
    case_id="FP_DE_13",
    lang="de",
    call_type="discovery",
    template_id="generic_discovery",
    title="Discovery: Budget-Einwand am Call-Ende ungelöst (13:50)",
    description=(
        "Late-breaking budget objection at 13:50; rep acknowledges it verbally "
        "but immediately surrenders momentum with 'nächstes Quartal' — "
        "neither resolves the objection nor secures a concrete next step."
    ),
    timeline=_FP_DE_13_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="unresolved_end",
            timestamp_seconds=860.0,
            evidence_event_id="fp13_co1",
            expected_finding=(
                "Budget objection surfaced at 13:50 ('nicht mehr machbar für dieses Jahr'). "
                "Rep acknowledged it but closed with 'nächstes Quartal nochmal' — "
                "no date, no owner, strength=0.15. "
                "Engine must flag: clear_next_step_proposed = no; objection unresolved at end."
            ),
            severity="high",
            rubric_item_affected="clear_next_step_proposed",
        ),
    ),
)


# ---------------------------------------------------------------------------
# Planted-flaw case registry
# ---------------------------------------------------------------------------

# --- FP_DE_14 — Discovery: acknowledged security objection unresolved at end ---

_FP_DE_14_TL = _timeline(
    questions=[
        _question("fp14_q1", 35.0,
                  "Was sind die größten Herausforderungen beim Onboarding neuer Reps?",
                  speaker="rep", qtype="open"),
        _question("fp14_q2", 155.0,
                  "Wie viel Zeit verbringen Sie derzeit mit manuellem Call-Review?",
                  speaker="rep", qtype="open"),
    ],
    pain_points=[
        _pain("fp14_pp1", 115.0,
              "Das Onboarding neuer Reps dauert bei uns mindestens 4 Monate."),
    ],
    claims=[
        _claim("fp14_c1", 200.0,
               "Numi reduziert die Onboarding-Zeit auf unter 2 Monate — das haben Kunden bestätigt.",
               claim_type="roi", quantified=True),
        _claim("fp14_c2", 480.0,
               "Wir speichern alle Daten ausschließlich auf Servern in Deutschland.",
               claim_type="feature", quantified=False),
    ],
    objections=[
        _objection("fp14_obj1", 540.0,
                   "Ich muss kurz nachfragen — wo werden unsere Gesprächsdaten eigentlich gespeichert? "
                   "Das ist für unsere IT-Abteilung ein wichtiges Thema.",
                   otype="privacy", acknowledged=True, addressed=True, resolved=False),
    ],
    commitments=[
        _commitment("fp14_co1", 610.0,
                    "Ich schicke Ihnen Donnerstag eine Kalendereinladung für eine Demo.",
                    speaker="rep", strength=0.9, has_date=True, has_owner=True),
    ],
)

_FP_DE_14 = PlantedFlawCase(
    case_id="FP_DE_14",
    lang="de",
    call_type="discovery",
    template_id="generic_discovery",
    title="Discovery: Datenschutz-Einwand anerkannt aber ungelöst (9:00)",
    description=(
        "Prospect fragt bei 9:00 nach Datenspeicherort. Rep beantwortet die Frage, "
        "aber Prospect bestätigt keine Zufriedenheit — Einwand bleibt in der Luft."
    ),
    timeline=_FP_DE_14_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="unresolved_objection_at_end",
            timestamp_seconds=540.0,
            evidence_event_id="fp14_obj1",
            expected_finding=(
                "Privacy objection at 9:00 was acknowledged and addressed "
                "('Wir speichern Daten in Deutschland') but prospect never "
                "verbally accepted the response — objection unresolved at call end. "
                "Engine must flag: unresolved_objection_at_end."
            ),
            severity="high",
            rubric_item_affected=None,
        ),
    ),
)


# --- FP_DE_15 — Discovery: pain present but no quantified backing -----------

_FP_DE_15_TL = _timeline(
    questions=[
        _question("fp15_q1", 40.0,
                  "Welche Probleme haben Sie bei der Qualitätssicherung in Ihrem Sales-Team?",
                  speaker="rep", qtype="open"),
        _question("fp15_q2", 180.0,
                  "Wie oft reviewen Ihre Teamleads einzelne Calls?",
                  speaker="rep", qtype="open"),
    ],
    pain_points=[
        _pain("fp15_pp1", 95.0,
              "Ich reviewe zu wenige Calls — es fühlt sich immer sehr zufällig an."),
        _pain("fp15_pp2", 205.0,
              "Neuen Reps fehlt systematisches Feedback in den ersten Wochen."),
    ],
    claims=[
        _claim("fp15_c1", 260.0,
               "Numi analysiert automatisch jeden Call und gibt strukturiertes Feedback.",
               claim_type="feature", quantified=False),
        _claim("fp15_c2", 320.0,
               "Sie sehen in Echtzeit, wo Ihre Reps im Gespräch verlieren.",
               claim_type="feature", quantified=False),
        _claim("fp15_c3", 410.0,
               "Viele Teams berichten von deutlich besserer Coaching-Effizienz.",
               claim_type="social_proof", quantified=False),
    ],
    commitments=[
        _commitment("fp15_co1", 480.0,
                    "Ich sende Ihnen morgen einen Demo-Link für Montag 10 Uhr.",
                    speaker="rep", strength=0.9, has_date=True, has_owner=True),
    ],
)

_FP_DE_15 = PlantedFlawCase(
    case_id="FP_DE_15",
    lang="de",
    call_type="discovery",
    template_id="generic_discovery",
    title="Discovery: Pain angesprochen, kein einziger Beweis mit Zahlen",
    description=(
        "Prospect nennt zwei klare Probleme. Rep reagiert mit drei Feature-Claims "
        "und einem Social-Proof — aber keine einzige Zahl, kein Kundenresultat "
        "mit Metriken. Schmerz bleibt unbewiesen."
    ),
    timeline=_FP_DE_15_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="pain_not_quantified",
            timestamp_seconds=None,
            evidence_event_id=None,
            expected_finding=(
                "Two pain points were mentioned by the prospect "
                "('zu wenige Calls reviewen', 'systematisches Feedback fehlt') "
                "but no quantified claim was made in the entire call. "
                "All three claims are unquantified feature or social-proof statements. "
                "Engine must flag: pain_not_quantified."
            ),
            severity="high",
            rubric_item_affected=None,
        ),
    ),
)


# --- FP_DE_16 — Demo: price discussed before value is established -----------

_FP_DE_16_TL = _timeline(
    questions=[
        _question("fp16_q1", 60.0,
                  "Was sind die drei Dinge, die Sie in der Demo unbedingt sehen möchten?",
                  speaker="rep", qtype="open"),
        _question("fp16_q2", 1020.0,
                  "Haben Sie noch Fragen zu dem, was ich Ihnen gezeigt habe?",
                  speaker="rep", qtype="open"),
    ],
    claims=[
        _claim("fp16_c1", 120.0,
               "Im Dashboard sehen Sie alle Calls auf einen Blick.",
               claim_type="feature", quantified=False),
        _claim("fp16_c2", 350.0,
               "Das Scoring läuft komplett automatisch — keine manuelle Arbeit.",
               claim_type="feature", quantified=False),
        _claim("fp16_c3", 550.0,
               "Sie können Feedback direkt aus dem Tool heraus an Reps senden.",
               claim_type="feature", quantified=False),
        _claim("fp16_c4", 920.0,
               "Kunden sparen erheblich Zeit beim wöchentlichen Review.",
               claim_type="roi", quantified=False),
    ],
    pricing_mentions=[
        _pricing("fp16_pr1", 220.0,
                 "Prospect: Bevor wir weitermachen — was kostet das Ganze ungefähr?",
                 who_initiated="prospect", anchored_to_value=False),
        _pricing("fp16_pr2", 232.0,
                 "Rep: Das Starter-Paket liegt bei 299 Euro pro Monat.",
                 who_initiated="rep", anchored_to_value=False),
    ],
    commitments=[
        _commitment("fp16_co1", 1050.0,
                    "Ich schicke Ihnen heute noch das Angebot per E-Mail.",
                    speaker="rep", strength=0.85, has_date=True, has_owner=True),
    ],
)

_FP_DE_16 = PlantedFlawCase(
    case_id="FP_DE_16",
    lang="de",
    call_type="demo",
    template_id="saas_outbound",
    title="Demo: Preis bei 3:52 diskutiert bevor Wert etabliert wurde",
    description=(
        "Prospect fragt bei 3:52 nach dem Preis. Rep nennt 299 Euro, ohne je "
        "einen quantifizierten ROI genannt zu haben — die einzigen Claims sind "
        "reine Feature-Beschreibungen. Rep verhandelt aus der Schwäche heraus."
    ),
    timeline=_FP_DE_16_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="price_before_value",
            timestamp_seconds=220.0,
            evidence_event_id="fp16_pr1",
            expected_finding=(
                "Prospect asked for price at 3:52 and rep answered (299 EUR) "
                "before any quantified value claim was established. "
                "All four claims in the call are unquantified features or vague ROI. "
                "Engine must flag: price discussed before value established."
            ),
            severity="high",
            rubric_item_affected=None,
        ),
    ),
)


# --- FP_DE_17 — Discovery: missed objection at 14:32 (demo moment) ---------
# Signature demo case: strong call through 14:31, then prospect raises a
# competitor/timing objection at exactly 872s — rep continues without a word.

_FP_DE_17_TL = _timeline(
    questions=[
        _question("fp17_q1", 32.0,
                  "Was ist gerade Ihr größtes Coaching-Bottleneck im Außendienst?",
                  speaker="rep", qtype="open"),
        _question("fp17_q2", 145.0,
                  "Wie viele Reps reviewen Sie pro Woche manuell?",
                  speaker="rep", qtype="open"),
        _question("fp17_q3", 408.0,
                  "Welche Metriken schauen Sie sich bei einem guten Call an?",
                  speaker="rep", qtype="open"),
    ],
    pain_points=[
        _pain("fp17_pp1", 100.0,
              "Ich schaffe nicht mehr als 2-3 Calls pro Woche zu reviewen — und mein Team hat 8 Reps."),
        _pain("fp17_pp2", 298.0,
              "Das Feedback kommt immer zu spät — die Reps haben das Gespräch dann schon vergessen."),
    ],
    claims=[
        _claim("fp17_c1", 195.0,
               "Numi reviewt automatisch jeden Call innerhalb von 90 Sekunden.",
               claim_type="feature", quantified=False),
        _claim("fp17_c2", 480.0,
               "Teams mit Numi reduzieren ihre Ramp-Zeit im Schnitt um 40 %.",
               claim_type="roi", quantified=True),
        _claim("fp17_c3", 620.0,
               "Wir haben Kunden, die jetzt 100 % ihrer Calls gecoacht bekommen — statt vorher 5 %.",
               claim_type="social_proof", quantified=True),
    ],
    buying_signals=[
        _buying_signal("fp17_bs1", 710.0,
                       "Das klingt sehr interessant — wie ist das mit unserem CRM integriert?",
                       signal_type="implementation", rep_response="capitalized"),
    ],
    objections=[
        _objection("fp17_obj1", 872.0,
                   "Ehrlich gesagt, wir schauen uns gerade noch andere Anbieter an — "
                   "ich bin noch nicht sicher, ob der Zeitpunkt für uns stimmt.",
                   otype="timing", acknowledged=False, addressed=False, resolved=False),
    ],
    commitments=[
        _commitment("fp17_co1", 980.0,
                    "Ich sende Ihnen heute noch eine Kalendereinladung für Donnerstag 14 Uhr.",
                    speaker="rep", strength=0.9, has_date=True, has_owner=True),
    ],
)

_FP_DE_17 = PlantedFlawCase(
    case_id="FP_DE_17",
    lang="de",
    call_type="discovery",
    template_id="generic_discovery",
    title="Discovery: verpasster Competitor/Timing-Einwand bei 14:32 (Demo-Moment)",
    description=(
        "Starker Call bis 14:31 mit echten Schmerzen, ROI-Claims und einem Kaufsignal. "
        "Bei exakt 14:32 signalisiert der Prospect einen laufenden Wettbewerbsvergleich "
        "und Timing-Zweifel. Rep ignoriert es vollständig und bucht einfach den nächsten Termin."
    ),
    timeline=_FP_DE_17_TL,
    flaw_manifest=(
        PlantedFlawEntry(
            flaw_type="missed_objection",
            timestamp_seconds=872.0,
            evidence_event_id="fp17_obj1",
            expected_finding=(
                "Prospect raised a competitor/timing objection at 14:32 "
                "('wir schauen uns gerade noch andere Anbieter an — ich bin nicht sicher, "
                "ob der Zeitpunkt stimmt'). "
                "Rep did not acknowledge or address it — immediately closed with a calendar invite. "
                "Engine must flag: objection_acknowledged_before_answered = no."
            ),
            severity="critical",
            rubric_item_affected="objection_acknowledged_before_answered",
        ),
    ),
)


PLANTED_FLAW_CASES: dict[str, PlantedFlawCase] = {
    c.case_id: c for c in (
        _FP_DE_01, _FP_DE_02, _FP_DE_03, _FP_DE_04, _FP_DE_05,
        _FP_DE_06, _FP_DE_07, _FP_DE_08, _FP_DE_09, _FP_DE_10,
        _FP_DE_11, _FP_DE_12, _FP_DE_13,
        _FP_DE_14, _FP_DE_15, _FP_DE_16, _FP_DE_17,
    )
}


# ---------------------------------------------------------------------------
# Contrast pairs — strong_timeline = weak timeline + exactly one fix
# ---------------------------------------------------------------------------
# Strong version is derived by swapping or adding the single corrective event.
# Everything else (questions, pain_points, other claims, timestamps) is
# unchanged — separation testing requires the flaw to be the sole difference.
# ---------------------------------------------------------------------------


# CP_01: FP_DE_01 weak (missed budget objection) → strong (acknowledged)
_CP_01_STRONG = _add_to_timeline(
    _swap_event(
        _FP_DE_01_TL, "objections", "fp01_obj1",
        _objection("fp01_obj1", 267.0,
                   "Ehrlich gesagt, unser Budget für Q3 ist schon komplett vergeben. "
                   "Ich sehe da gerade keinen Spielraum.",
                   otype="budget", acknowledged=True, addressed=True, resolved=False),
    ),
    claims=[
        _claim("fp01_c_ack", 278.0,
               "Rep: Das kenne ich — das ist ein häufiges Thema. Darf ich kurz fragen, "
               "wie die Budget-Planung für Q4 bei Ihnen aussieht?",
               claim_type="feature", quantified=False),
    ],
)

_CP_01 = ContrastPair(
    pair_id="CP_01",
    call_type="discovery",
    template_id="generic_discovery",
    flaw_type="missed_objection",
    description=(
        "Same discovery call as FP_DE_01. Only difference: rep acknowledges "
        "the budget objection at 4:27 and bridges to Q4 planning."
    ),
    weak_case_id="FP_DE_01",
    strong_timeline=_CP_01_STRONG,
)


# CP_02: FP_DE_02 weak (no number) → strong (one quantified ROI claim added)
_CP_02_STRONG = _swap_event(
    _FP_DE_02_TL, "claims", "fp02_c2",
    _claim("fp02_c2", 270.0,
           "Unsere Kunden sparen im Schnitt 4,5 Stunden pro Woche beim manuellen Review.",
           claim_type="roi", quantified=True),
)

_CP_02 = ContrastPair(
    pair_id="CP_02",
    call_type="discovery",
    template_id="generic_discovery",
    flaw_type="no_number_named",
    description=(
        "Same discovery call as FP_DE_02. Only difference: one ROI claim "
        "now carries a concrete number (4.5 Stunden/Woche)."
    ),
    weak_case_id="FP_DE_02",
    strong_timeline=_CP_02_STRONG,
)


# CP_03: FP_DE_03 weak (immediate discount cave) → strong (held price, asked question)
_CP_03_STRONG = _swap_event(
    _FP_DE_03_TL, "pricing_mentions", "fp03_pr2",
    _pricing("fp03_pr2",
             492.0,
             "Rep: Ich verstehe, dass 499 Euro viel wirkt — was wäre denn der "
             "Hauptunterschied zwischen 499 und einem Budget, das Sie verteidigen könnten?"),
)

_CP_03 = ContrastPair(
    pair_id="CP_03",
    call_type="discovery",
    template_id="generic_discovery",
    flaw_type="discount_cave",
    description=(
        "Same discovery call as FP_DE_03. Only difference: instead of immediately "
        "dropping to 350, rep asks a budget-framing question to hold price."
    ),
    weak_case_id="FP_DE_03",
    strong_timeline=_CP_03_STRONG,
)


# CP_04: FP_DE_04 weak (no next step after buying signal) → strong (concrete next step added)
_CP_04_STRONG = _add_to_timeline(
    _FP_DE_04_TL,
    commitments=[
        _commitment("fp04_co1", 420.0,
                    "Dann schlage ich vor: Ich schicke Ihnen heute noch einen "
                    "Kalender-Link — 30 Minuten Demo, diese Woche Donnerstag 14 Uhr.",
                    speaker="rep", strength=0.95, has_date=True, has_owner=True),
    ],
)

_CP_04 = ContrastPair(
    pair_id="CP_04",
    call_type="discovery",
    template_id="generic_discovery",
    flaw_type="unresolved_end",
    description=(
        "Same discovery call as FP_DE_04. Only difference: rep responds to "
        "the buying signal with a concrete Thursday-2pm demo slot."
    ),
    weak_case_id="FP_DE_04",
    strong_timeline=_CP_04_STRONG,
)


# CP_05: FP_DE_05 weak (fake 'nächste Woche') → strong (specific date/time commitment)
_CP_05_STRONG = _swap_event(
    _FP_DE_05_TL, "commitments", "fp05_co1",
    _commitment("fp05_co1", 990.0,
                "Perfekt — ich schicke Ihnen jetzt sofort eine Kalendereinladung: "
                "Dienstag, den 17. um 10 Uhr, 30 Minuten.",
                speaker="rep", strength=0.95, has_date=True, has_owner=True),
)

_CP_05 = ContrastPair(
    pair_id="CP_05",
    call_type="discovery",
    template_id="generic_discovery",
    flaw_type="fake_next_step",
    description=(
        "Same discovery call as FP_DE_05. Only difference: rep replaces "
        "the vague 'nächste Woche' with a specific Tuesday-10am invite."
    ),
    weak_case_id="FP_DE_05",
    strong_timeline=_CP_05_STRONG,
)


# CP_06: FP_DE_06 weak (DSGVO objection missed) → strong (DSGVO addressed)
_CP_06_STRONG = _add_to_timeline(
    _swap_event(
        _FP_DE_06_TL, "objections", "fp06_obj1",
        _objection("fp06_obj1", 495.0,
                   "Wo werden eigentlich unsere Call-Daten gespeichert? "
                   "Das ist für uns ein DSGVO-Thema.",
                   otype="privacy", acknowledged=True, addressed=True, resolved=True),
    ),
    claims=[
        _claim("fp06_c_dsgvo", 508.0,
               "Rep: Sehr gute Frage — alle Daten werden ausschließlich auf Server "
               "in Deutschland (Frankfurt) gespeichert. Wir haben einen AVV, "
               "den ich Ihnen sofort mitschicke.",
               claim_type="feature", quantified=False),
    ],
)

_CP_06 = ContrastPair(
    pair_id="CP_06",
    call_type="discovery",
    template_id="generic_discovery",
    flaw_type="missed_objection",
    description=(
        "Same discovery call as FP_DE_06. Only difference: rep acknowledges "
        "the DSGVO concern and provides the Frankfurt-server + AVV answer."
    ),
    weak_case_id="FP_DE_06",
    strong_timeline=_CP_06_STRONG,
)


# CP_07: FP_DE_07 weak (no number in demo) → strong (one quantified claim added)
_CP_07_STRONG = _swap_event(
    _FP_DE_07_TL, "claims", "fp07_c4",
    _claim("fp07_c4", 780.0,
           "Ein Kunde aus dem E-Commerce hat die Ramp-Zeit seiner Reps "
           "mit Numi von 14 auf 8 Wochen gesenkt — das sind 43 % schneller.",
           claim_type="roi", quantified=True),
)

_CP_07 = ContrastPair(
    pair_id="CP_07",
    call_type="demo",
    template_id="saas_outbound",
    flaw_type="no_number_named",
    description=(
        "Same demo call as FP_DE_07. Only difference: the social-proof claim "
        "is replaced with a concrete customer ROI result (43 % faster ramp)."
    ),
    weak_case_id="FP_DE_07",
    strong_timeline=_CP_07_STRONG,
)


# CP_08: FP_DE_09 weak (immediate −35 % cave) → strong (held price + concession ask)
_CP_08_STRONG = _swap_event(
    _FP_DE_09_TL, "pricing_mentions", "fp09_pr2",
    _pricing("fp09_pr2", 188.0,
             "Rep: 1.200 ist unser Standardpreis und der bildet unseren Support-Level ab. "
             "Wenn Sie jetzt für 12 Monate abschließen, kann ich Ihnen den ersten "
             "Monat kostenlos dazugeben — wäre das ein Ansatz?"),
)

_CP_08 = ContrastPair(
    pair_id="CP_08",
    call_type="negotiation",
    template_id="generic_discovery",
    flaw_type="discount_cave",
    description=(
        "Same negotiation as FP_DE_09. Only difference: rep holds the 1200 list "
        "price and offers a free first month on a 12-month commitment instead of "
        "immediately dropping to 780."
    ),
    weak_case_id="FP_DE_09",
    strong_timeline=_CP_08_STRONG,
)


# CP_09: FP_DE_10 weak (vague 'nächste Woche') → strong (contract deadline named)
_CP_09_STRONG = _swap_event(
    _FP_DE_10_TL, "commitments", "fp10_co1",
    _commitment("fp10_co1", 490.0,
                "Perfekt — ich schicke Ihnen bis Freitag, 17 Uhr, den Vertragsentwurf. "
                "Können wir Dienstag 11 Uhr als Review-Termin festhalten?",
                speaker="rep", strength=0.95, has_date=True, has_owner=True),
)

_CP_09 = ContrastPair(
    pair_id="CP_09",
    call_type="negotiation",
    template_id="generic_discovery",
    flaw_type="fake_next_step",
    description=(
        "Same negotiation as FP_DE_10. Only difference: rep replaces the vague "
        "'nächste Woche' with a Friday contract deadline + Tuesday review slot."
    ),
    weak_case_id="FP_DE_10",
    strong_timeline=_CP_09_STRONG,
)


# CP_10: FP_DE_13 weak (late objection → vague close) → strong (bridge to next quarter)
_CP_10_STRONG = _swap_event(
    _FP_DE_13_TL, "commitments", "fp13_co1",
    _commitment("fp13_co1", 860.0,
                "Verstanden — Q4 ist realistischer. Dann lass uns schon jetzt einen "
                "Termin für Oktober blocken: ich schicke Ihnen heute noch eine "
                "Kalendereinladung für den 8. Oktober 10 Uhr.",
                speaker="rep", strength=0.85, has_date=True, has_owner=True),
)

_CP_10 = ContrastPair(
    pair_id="CP_10",
    call_type="discovery",
    template_id="generic_discovery",
    flaw_type="unresolved_end",
    description=(
        "Same discovery call as FP_DE_13. Only difference: instead of the vague "
        "'nächstes Quartal nochmal', rep books a specific October 8 slot on the call."
    ),
    weak_case_id="FP_DE_13",
    strong_timeline=_CP_10_STRONG,
)


# CP_11: FP_DE_14 weak (acknowledged, unresolved) → strong (resolved)
_CP_11_STRONG = _swap_event(
    _FP_DE_14_TL, "objections", "fp14_obj1",
    _objection("fp14_obj1", 540.0,
               "Ich muss kurz nachfragen — wo werden unsere Gesprächsdaten eigentlich gespeichert? "
               "Das ist für unsere IT-Abteilung ein wichtiges Thema.",
               otype="privacy", acknowledged=True, addressed=True, resolved=True),
)

_CP_11 = ContrastPair(
    pair_id="CP_11",
    call_type="discovery",
    template_id="generic_discovery",
    flaw_type="unresolved_objection_at_end",
    description=(
        "Same discovery call as FP_DE_14. Only difference: prospect explicitly "
        "accepts the rep's data-residency answer — objection resolved."
    ),
    weak_case_id="FP_DE_14",
    strong_timeline=_CP_11_STRONG,
)


# CP_12: FP_DE_15 weak (pain, no numbers) → strong (one quantified claim added)
_CP_12_STRONG = _swap_event(
    _FP_DE_15_TL, "claims", "fp15_c3",
    _claim("fp15_c3", 410.0,
           "Teams ähnlicher Größe berichten von 4,5 Stunden gespartem Review-Aufwand pro Woche.",
           claim_type="roi", quantified=True),
)

_CP_12 = ContrastPair(
    pair_id="CP_12",
    call_type="discovery",
    template_id="generic_discovery",
    flaw_type="pain_not_quantified",
    description=(
        "Same discovery call as FP_DE_15. Only difference: the social-proof claim "
        "is replaced with a concrete ROI figure (4.5 h/week saved)."
    ),
    weak_case_id="FP_DE_15",
    strong_timeline=_CP_12_STRONG,
)


# CP_13: FP_DE_16 weak (price before value) → strong (quantified claim precedes price)
_CP_13_STRONG = _add_to_timeline(
    _FP_DE_16_TL,
    claims=[
        _claim("fp16_c_roi", 100.0,
               "Teams ähnlicher Größe sparen im Schnitt 4 Stunden pro Woche beim Call-Review — "
               "das sind über 200 Stunden pro Jahr.",
               claim_type="roi", quantified=True),
    ],
)

_CP_13 = ContrastPair(
    pair_id="CP_13",
    call_type="demo",
    template_id="saas_outbound",
    flaw_type="price_before_value",
    description=(
        "Same demo call as FP_DE_16. Only difference: a quantified ROI claim "
        "(4 h/week, 200 h/year) is added at 1:40, before the prospect asks about "
        "price at 3:52 — value is established first."
    ),
    weak_case_id="FP_DE_16",
    strong_timeline=_CP_13_STRONG,
)


# CP_14: FP_DE_17 weak (missed timing objection at 14:32) → strong (acknowledged)
_CP_14_STRONG = _add_to_timeline(
    _swap_event(
        _FP_DE_17_TL, "objections", "fp17_obj1",
        _objection("fp17_obj1", 872.0,
                   "Ehrlich gesagt, wir schauen uns gerade noch andere Anbieter an — "
                   "ich bin noch nicht sicher, ob der Zeitpunkt für uns stimmt.",
                   otype="timing", acknowledged=True, addressed=True, resolved=False),
    ),
    claims=[
        _claim("fp17_c_ack", 885.0,
               "Rep: Das kenne ich gut. Darf ich kurz fragen, was Ihnen im Vergleich "
               "am wichtigsten ist — damit ich sicherstellen kann, dass Sie das heute sehen?",
               claim_type="feature", quantified=False),
    ],
)

_CP_14 = ContrastPair(
    pair_id="CP_14",
    call_type="discovery",
    template_id="generic_discovery",
    flaw_type="missed_objection",
    description=(
        "Same discovery call as FP_DE_17. Only difference: rep acknowledges the "
        "competitor/timing objection at 14:32 and bridges with a qualifying question."
    ),
    weak_case_id="FP_DE_17",
    strong_timeline=_CP_14_STRONG,
)


# ---------------------------------------------------------------------------
# Contrast pair registry
# ---------------------------------------------------------------------------

CONTRAST_PAIRS: tuple[ContrastPair, ...] = (
    _CP_01, _CP_02, _CP_03, _CP_04, _CP_05,
    _CP_06, _CP_07, _CP_08, _CP_09, _CP_10,
    _CP_11, _CP_12, _CP_13, _CP_14,
)
