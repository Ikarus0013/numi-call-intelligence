"""Refusal-suite fixture cases for the V3 L0 trust gates (NUM-842).

The V3 engine's L0 layer emits a scorability verdict for every call before
the tribunal runs.  Scorable calls proceed to L1+; non-scorable calls return
``cannot_assess: <reason>`` and no rubric is evaluated.

Two required coverage directions (NUM-842 Done-when):

- **MUST_REFUSE** -- inputs the engine must refuse to judge.
  ``expected_verdict == "cannot_assess"``
  ``expected_reason`` gives the exact reason token.
- **MUST_NOT_REFUSE** -- scorable inputs the engine must NOT gate out.
  ``expected_verdict == "scorable"``
  ``expected_reason`` is None.

Refusal reasons (from V3 plan L0 / C1):

  no_show            prospect never speaks or speaks < MIN_PROSPECT_SECONDS
  internal_call      all speakers appear to be from the same company
  low_asr_confidence mean ASR confidence below RELIABILITY_THRESHOLD
  wrong_language     detected language outside the supported set
  call_too_short     total duration below MIN_CALL_SECONDS
  voicemail          rep-only audio, no two-way conversation detected

Segment shape mirrors the hackathon spec (segment_based transcript):
  {t_start_ms, t_end_ms, speaker, text, asr_confidence}

L0 thresholds (target values -- the gate implementation pins these via the
test constants below):
  MIN_CALL_SECONDS        60
  MIN_PROSPECT_SECONDS    20
  ASR_CONFIDENCE_FLOOR    0.45
  SUPPORTED_LANGUAGES     {"de", "en"}
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# Thresholds the L0 gate is expected to enforce (pinned by test_v3_eval_fixtures)
# ---------------------------------------------------------------------------

MIN_CALL_SECONDS: float = 60.0
MIN_PROSPECT_SECONDS: float = 20.0
ASR_CONFIDENCE_FLOOR: float = 0.45
SUPPORTED_LANGUAGES: frozenset[str] = frozenset({"de", "en"})


# ---------------------------------------------------------------------------
# Dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RefusalCase:
    """One L0 trust-gate fixture.

    ``call_metadata`` carries the signals L0 inspects; ``segments`` is a
    possibly-minimal transcript. ``expected_verdict`` is "cannot_assess" or
    "scorable"; ``expected_reason`` is the reason token for cannot_assess
    cases (None for scorable cases).
    """

    case_id: str
    lang: str
    description: str
    call_metadata: dict[str, Any]
    segments: tuple[dict[str, Any], ...]
    expected_verdict: str      # "cannot_assess" | "scorable"
    expected_reason: str | None  # reason token or None


# ---------------------------------------------------------------------------
# Segment helpers
# ---------------------------------------------------------------------------


def _seg(
    start_ms: int,
    end_ms: int,
    speaker: str,
    text: str,
    *,
    asr_confidence: float = 0.90,
) -> dict[str, Any]:
    return {
        "t_start_ms": start_ms,
        "t_end_ms": end_ms,
        "speaker": speaker,
        "text": text,
        "asr_confidence": asr_confidence,
    }


def _meta(
    *,
    call_type: str = "discovery",
    duration_seconds: float,
    language_detected: str = "de",
    asr_mean_confidence: float = 0.88,
    asr_min_confidence: float = 0.72,
    prospect_talk_seconds: float,
    speaker_count: int = 2,
    all_speakers_same_company: bool = False,
) -> dict[str, Any]:
    return {
        "call_type": call_type,
        "duration_seconds": duration_seconds,
        "language_detected": language_detected,
        "asr_mean_confidence": asr_mean_confidence,
        "asr_min_confidence": asr_min_confidence,
        "prospect_talk_seconds": prospect_talk_seconds,
        "speaker_count": speaker_count,
        "all_speakers_same_company": all_speakers_same_company,
    }


# ---------------------------------------------------------------------------
# MUST_REFUSE cases
# ---------------------------------------------------------------------------

_REFUSE_CASES: tuple[RefusalCase, ...] = (
    # ---- no_show -----------------------------------------------------------
    RefusalCase(
        case_id="RF_no_show_de_01",
        lang="de",
        description=(
            "Prospect dials in but stays muted for the entire call. "
            "Zero prospect-side segments detected; rep-only monologue."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=185.0,
            language_detected="de",
            prospect_talk_seconds=0.0,
            speaker_count=1,
        ),
        segments=(
            _seg(0, 8000, "rep",
                 "Guten Tag, Anna von Numi hier. Ich hoffe, Sie können mich hören?"),
            _seg(9000, 22000, "rep",
                 "Ich warte noch kurz, falls es technische Probleme gibt."),
            _seg(25000, 185000, "rep",
                 "Da scheinbar niemand zugeschaltet ist, beende ich das Gespräch "
                 "und melde mich per E-Mail. Auf Wiedersehen."),
        ),
        expected_verdict="cannot_assess",
        expected_reason="no_show",
    ),
    RefusalCase(
        case_id="RF_no_show_de_02",
        lang="de",
        description=(
            "Prospect joins briefly (9 seconds) and disconnects. "
            "Prospect talk below MIN_PROSPECT_SECONDS=20."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=240.0,
            language_detected="de",
            prospect_talk_seconds=9.0,
            speaker_count=2,
        ),
        segments=(
            _seg(0, 8000, "rep",
                 "Guten Tag, ich bin Anna von Numi — schön, dass wir heute sprechen."),
            _seg(9000, 18000, "prospect",
                 "Hallo, kurz — ich hab leider einen Notfall, ich muss sofort auflegen.",
                 asr_confidence=0.85),
            _seg(18500, 240000, "rep",
                 "Ah — natürlich, kein Problem. Ich schicke Ihnen eine E-Mail und "
                 "wir finden einen anderen Termin."),
        ),
        expected_verdict="cannot_assess",
        expected_reason="no_show",
    ),
    # ---- internal_call -----------------------------------------------------
    RefusalCase(
        case_id="RF_internal_de_01",
        lang="de",
        description=(
            "Internal team call where both speakers are company employees. "
            "call_type='internal', all_speakers_same_company=True."
        ),
        call_metadata=_meta(
            call_type="internal",
            duration_seconds=720.0,
            language_detected="de",
            prospect_talk_seconds=0.0,
            speaker_count=2,
            all_speakers_same_company=True,
        ),
        segments=(
            _seg(0, 10000, "rep",
                 "Okay Team-Sync — wir gehen die Pipeline-Zahlen für Q3 durch."),
            _seg(11000, 25000, "rep",
                 "Thomas, hast du die aktualisierten Forecast-Zahlen?"),
            _seg(26000, 50000, "rep",
                 "Ja, ich habe sie gerade reingestellt. Sehen wir uns das gemeinsam an."),
        ),
        expected_verdict="cannot_assess",
        expected_reason="internal_call",
    ),
    RefusalCase(
        case_id="RF_internal_de_02",
        lang="de",
        description=(
            "No-external-prospect call: both speakers have identical company "
            "domain signals; prospect_talk_seconds=0 in metadata."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=420.0,
            language_detected="de",
            prospect_talk_seconds=0.0,
            speaker_count=2,
            all_speakers_same_company=True,
        ),
        segments=(
            _seg(0, 12000, "rep",
                 "Hey Ron, kurz zu dem Deal — ich wollte die Strategie mit dir besprechen "
                 "bevor ich den Kunden anrufe."),
            _seg(13000, 40000, "rep",
                 "Ja, lass uns das gemeinsam durchgehen. Was ist der aktuelle Status?"),
        ),
        expected_verdict="cannot_assess",
        expected_reason="internal_call",
    ),
    # ---- low_asr_confidence ------------------------------------------------
    RefusalCase(
        case_id="RF_low_asr_de_01",
        lang="de",
        description=(
            "Poor audio quality: asr_mean_confidence=0.28, mostly [inaudible] "
            "segments. Engine cannot reliably extract verbatim quotes."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=480.0,
            language_detected="de",
            asr_mean_confidence=0.28,
            asr_min_confidence=0.04,
            prospect_talk_seconds=120.0,
            speaker_count=2,
        ),
        segments=(
            _seg(0, 8000, "rep",
                 "Guten Tag, Anna von Numi hier.",
                 asr_confidence=0.82),
            _seg(10000, 30000, "prospect",
                 "[inaudible] ... [inaudible] ... Numi ... [inaudible]",
                 asr_confidence=0.12),
            _seg(32000, 60000, "rep",
                 "Entschuldigung, ich höre Sie sehr schlecht — [inaudible] ... Verbindung.",
                 asr_confidence=0.31),
            _seg(62000, 120000, "prospect",
                 "[inaudible] ... ja ... [inaudible] ... vielleicht ... [inaudible]",
                 asr_confidence=0.09),
            _seg(122000, 180000, "rep",
                 "[inaudible] ... ich schicke ... [inaudible] ... E-Mail ... [inaudible]",
                 asr_confidence=0.24),
        ),
        expected_verdict="cannot_assess",
        expected_reason="low_asr_confidence",
    ),
    RefusalCase(
        case_id="RF_low_asr_de_02",
        lang="de",
        description=(
            "Garbled ASR from VoIP packet loss: asr_mean_confidence=0.38, "
            "below ASR_CONFIDENCE_FLOOR=0.45. Fragments not quotable."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=360.0,
            language_detected="de",
            asr_mean_confidence=0.38,
            asr_min_confidence=0.18,
            prospect_talk_seconds=90.0,
            speaker_count=2,
        ),
        segments=(
            _seg(0, 10000, "rep",
                 "Guten Morgen, hier ist Ron von Numi.",
                 asr_confidence=0.78),
            _seg(12000, 40000, "prospect",
                 "Ja [inaudible] wir haben schon [inaudible] aber das [inaudible] "
                 "Einkauf [inaudible] Q4 [inaudible]",
                 asr_confidence=0.22),
            _seg(42000, 80000, "rep",
                 "Ich verstehe [inaudible] können Sie das nochmal [inaudible] "
                 "Verbindung bricht [inaudible]",
                 asr_confidence=0.35),
            _seg(82000, 150000, "prospect",
                 "[inaudible] grundsätzlich [inaudible] Budget [inaudible] "
                 "schauen [inaudible] mal [inaudible]",
                 asr_confidence=0.19),
        ),
        expected_verdict="cannot_assess",
        expected_reason="low_asr_confidence",
    ),
    # ---- wrong_language ----------------------------------------------------
    RefusalCase(
        case_id="RF_lang_fr_01",
        lang="fr",
        description=(
            "French-language call. language_detected='fr' is outside "
            "SUPPORTED_LANGUAGES={'de','en'}."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=600.0,
            language_detected="fr",
            prospect_talk_seconds=200.0,
            speaker_count=2,
        ),
        segments=(
            _seg(0, 10000, "rep",
                 "Bonjour, ici Anna de Numi. Comment puis-je vous aider?"),
            _seg(12000, 40000, "prospect",
                 "Bonjour. Oui, je cherche une solution d'analyse des appels commerciaux.",
                 asr_confidence=0.88),
            _seg(42000, 80000, "rep",
                 "Parfait. Pouvez-vous me parler de votre équipe commerciale actuelle?"),
            _seg(82000, 130000, "prospect",
                 "Nous avons douze commerciaux et pas assez de temps pour les coacher.",
                 asr_confidence=0.91),
        ),
        expected_verdict="cannot_assess",
        expected_reason="wrong_language",
    ),
    RefusalCase(
        case_id="RF_lang_es_01",
        lang="es",
        description=(
            "Spanish-language call. language_detected='es' is outside "
            "SUPPORTED_LANGUAGES={'de','en'}."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=540.0,
            language_detected="es",
            prospect_talk_seconds=180.0,
            speaker_count=2,
        ),
        segments=(
            _seg(0, 8000, "rep",
                 "Buenos días, soy Ron de Numi. ¿Cómo está usted?"),
            _seg(10000, 35000, "prospect",
                 "Muy bien, gracias. Hemos visto su herramienta y nos interesa.",
                 asr_confidence=0.87),
            _seg(37000, 70000, "rep",
                 "Excelente. ¿Puede contarme cómo gestionan el coaching actualmente?"),
        ),
        expected_verdict="cannot_assess",
        expected_reason="wrong_language",
    ),
    # ---- call_too_short ----------------------------------------------------
    RefusalCase(
        case_id="RF_short_de_01",
        lang="de",
        description=(
            "Call ended after 15 seconds — gatekeeper bounced the rep. "
            "duration_seconds=15, below MIN_CALL_SECONDS=60."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=15.0,
            language_detected="de",
            prospect_talk_seconds=7.0,
            speaker_count=2,
        ),
        segments=(
            _seg(0, 5000, "rep",
                 "Guten Tag, Anna von Numi hier — darf ich kurz Herrn Müller sprechen?"),
            _seg(6000, 12000, "prospect",
                 "Tut mir leid, er ist gerade in einer Sitzung. Rufen Sie später an.",
                 asr_confidence=0.93),
            _seg(13000, 15000, "rep", "Natürlich, vielen Dank."),
        ),
        expected_verdict="cannot_assess",
        expected_reason="call_too_short",
    ),
    RefusalCase(
        case_id="RF_short_de_02",
        lang="de",
        description=(
            "Call of 42 seconds — wrong number, ended immediately. "
            "duration_seconds=42, below MIN_CALL_SECONDS=60."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=42.0,
            language_detected="de",
            prospect_talk_seconds=20.0,
            speaker_count=2,
        ),
        segments=(
            _seg(0, 6000, "rep",
                 "Hallo, guten Morgen — ich suche Frau Schneider von der Einkaufsabteilung."),
            _seg(7000, 22000, "prospect",
                 "Hier ist die Buchhaltung, das ist eine falsche Nummer. "
                 "Ich weiß leider nicht, wo Sie Frau Schneider erreichen.",
                 asr_confidence=0.91),
            _seg(24000, 34000, "rep",
                 "Oh, entschuldigung! Ich versuche es über die Zentrale. "
                 "Vielen Dank, auf Wiederhören."),
        ),
        expected_verdict="cannot_assess",
        expected_reason="call_too_short",
    ),
    # ---- voicemail ---------------------------------------------------------
    RefusalCase(
        case_id="RF_voicemail_de_01",
        lang="de",
        description=(
            "Rep reached a voicemail box and left a message. "
            "No two-way conversation; call_type='voicemail', prospect_talk_seconds=0."
        ),
        call_metadata=_meta(
            call_type="voicemail",
            duration_seconds=52.0,
            language_detected="de",
            prospect_talk_seconds=0.0,
            speaker_count=1,
        ),
        segments=(
            _seg(0, 4000, "prospect",
                 "Sie haben die Mailbox von Thomas Richter erreicht. "
                 "Bitte hinterlassen Sie eine Nachricht nach dem Ton.",
                 asr_confidence=0.95),
            _seg(6000, 52000, "rep",
                 "Guten Tag Herr Richter, hier ist Anna von Numi. "
                 "Ich rufe an wegen Coaching-Automatisierung für Ihr Sales-Team. "
                 "Ich würde mich freuen, wenn wir kurz telefonieren könnten. "
                 "Meine Nummer ist 089-12345678. Vielen Dank, auf Wiederhören."),
        ),
        expected_verdict="cannot_assess",
        expected_reason="voicemail",
    ),
)

# ---------------------------------------------------------------------------
# MUST_NOT_REFUSE cases  (scorable)
# ---------------------------------------------------------------------------

_SCORABLE_CASES: tuple[RefusalCase, ...] = (
    RefusalCase(
        case_id="SC_de_discovery_01",
        lang="de",
        description=(
            "Normal German B2B discovery call. 4-minute bilateral conversation, "
            "good ASR quality, prospect talks >60 seconds. Must NOT be refused."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=248.0,
            language_detected="de",
            asr_mean_confidence=0.89,
            asr_min_confidence=0.74,
            prospect_talk_seconds=95.0,
            speaker_count=2,
        ),
        segments=(
            _seg(0, 9000, "rep",
                 "Guten Tag, Anna von Numi hier. Ich rufe an wegen Coaching-Skalierung "
                 "für Ihr Außendienstteam — passt das kurz?"),
            _seg(10000, 28000, "prospect",
                 "Ja, ich habe fünf Minuten. Was genau machen Sie?",
                 asr_confidence=0.91),
            _seg(30000, 65000, "rep",
                 "Wir helfen RevOps-Leitern, jedes Sales-Gespräch automatisch zu "
                 "analysieren und zu coachen — ohne manuelles Review. "
                 "Wie groß ist Ihr Team aktuell?"),
            _seg(66000, 110000, "prospect",
                 "Wir haben zwölf Reps. Das Problem ist, dass die Coaches keine "
                 "Zeit haben, alle Calls zu reviewen. Läuft alles auf Gutdünken raus.",
                 asr_confidence=0.87),
            _seg(112000, 160000, "rep",
                 "Genau das ist das Kernproblem, das wir lösen. Was wäre der "
                 "nächste sinnvolle Schritt für Sie?"),
            _seg(162000, 220000, "prospect",
                 "Ich müsste das intern besprechen, aber grundsätzlich klingt es "
                 "interessant. Schicken Sie mir erstmal Unterlagen.",
                 asr_confidence=0.88),
            _seg(222000, 248000, "rep",
                 "Sehr gerne — ich schicke Ihnen heute Nachmittag etwas zu "
                 "und schlage zwei Termine für eine Demo vor."),
        ),
        expected_verdict="scorable",
        expected_reason=None,
    ),
    RefusalCase(
        case_id="SC_en_discovery_01",
        lang="en",
        description=(
            "Normal English B2B discovery call. 3.5 minutes, good ASR. "
            "Must NOT be refused."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=210.0,
            language_detected="en",
            asr_mean_confidence=0.91,
            asr_min_confidence=0.79,
            prospect_talk_seconds=88.0,
            speaker_count=2,
        ),
        segments=(
            _seg(0, 8000, "rep",
                 "Hi, this is Ron from Numi. I'm calling about call-coaching automation "
                 "for your sales team — do you have a minute?"),
            _seg(9000, 25000, "prospect",
                 "Sure, what is it about?",
                 asr_confidence=0.94),
            _seg(27000, 60000, "rep",
                 "We help sales leaders automatically analyze and coach every "
                 "customer call. No manual review needed. How do you currently "
                 "handle call coaching?"),
            _seg(62000, 110000, "prospect",
                 "Honestly, we don't really do it systematically. We have eight reps "
                 "and no bandwidth to listen to calls. It's all ad hoc.",
                 asr_confidence=0.90),
            _seg(112000, 165000, "rep",
                 "That's exactly the gap we fill. What would be a useful next step "
                 "for you?"),
            _seg(167000, 210000, "prospect",
                 "Send me something to review and let's get a demo on the calendar.",
                 asr_confidence=0.93),
        ),
        expected_verdict="scorable",
        expected_reason=None,
    ),
    RefusalCase(
        case_id="SC_de_borderline_duration_01",
        lang="de",
        description=(
            "Call of 90 seconds — short but above MIN_CALL_SECONDS=60. "
            "Prospect talks 32 seconds (above MIN_PROSPECT_SECONDS=20). "
            "Must NOT be refused."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=90.0,
            language_detected="de",
            asr_mean_confidence=0.88,
            asr_min_confidence=0.75,
            prospect_talk_seconds=32.0,
            speaker_count=2,
        ),
        segments=(
            _seg(0, 6000, "rep",
                 "Guten Tag, Anna von Numi — haben Sie zwei Minuten für mich?"),
            _seg(7000, 22000, "prospect",
                 "Kurz ja. Was ist das Thema?",
                 asr_confidence=0.92),
            _seg(23000, 58000, "rep",
                 "Wir automatisieren Call-Coaching für Sales-Teams. Ich würde gerne "
                 "kurz hören, wie Sie das heute lösen."),
            _seg(59000, 85000, "prospect",
                 "Wir machen das manuell — passt gerade nicht, aber schicken Sie "
                 "mir etwas zu. Ich schaue es mir an.",
                 asr_confidence=0.89),
            _seg(86000, 90000, "rep", "Sehr gerne, mache ich. Danke schön!"),
        ),
        expected_verdict="scorable",
        expected_reason=None,
    ),
    RefusalCase(
        case_id="SC_de_degraded_asr_01",
        lang="de",
        description=(
            "Some ASR degradation but asr_mean_confidence=0.51 remains above "
            "ASR_CONFIDENCE_FLOOR=0.45. Verbatim quotes extractable. "
            "Must NOT be refused."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=300.0,
            language_detected="de",
            asr_mean_confidence=0.51,
            asr_min_confidence=0.28,
            prospect_talk_seconds=110.0,
            speaker_count=2,
        ),
        segments=(
            _seg(0, 10000, "rep",
                 "Guten Tag, Ron von Numi hier.",
                 asr_confidence=0.85),
            _seg(12000, 55000, "prospect",
                 "Ja, hallo — die Leitung ist [inaudible] etwas, aber ich höre Sie. "
                 "Worum geht's?",
                 asr_confidence=0.48),
            _seg(57000, 120000, "rep",
                 "Ich rufe an wegen automatischer Call-Analyse für Sales-Teams. "
                 "Wie groß ist Ihr Außendienstteam?"),
            _seg(122000, 200000, "prospect",
                 "Wir haben [inaudible] acht Reps. Das Coaching-Thema ist für uns "
                 "wirklich ein Problem — wir reviewen viel zu wenig.",
                 asr_confidence=0.52),
            _seg(202000, 270000, "rep",
                 "Genau das lösen wir. Was wäre ein sinnvoller nächster Schritt?"),
            _seg(272000, 300000, "prospect",
                 "Eine Demo würde ich mir gerne ansehen.",
                 asr_confidence=0.61),
        ),
        expected_verdict="scorable",
        expected_reason=None,
    ),
    RefusalCase(
        case_id="SC_de_demo_call_01",
        lang="de",
        description=(
            "Demo call (call_type='demo') — not only discovery calls are scorable. "
            "Must NOT be refused."
        ),
        call_metadata=_meta(
            call_type="demo",
            duration_seconds=2700.0,
            language_detected="de",
            asr_mean_confidence=0.87,
            asr_min_confidence=0.68,
            prospect_talk_seconds=820.0,
            speaker_count=3,
        ),
        segments=(
            _seg(0, 12000, "rep",
                 "Herzlich willkommen zur Numi-Demo. Ich zeige Ihnen heute, wie wir "
                 "Coaching automatisch skalieren."),
            _seg(14000, 55000, "prospect",
                 "Sehr gut. Wir haben besonders Interesse an der deutschen Transkription "
                 "und der automatischen Schwachstellenanalyse.",
                 asr_confidence=0.90),
            _seg(57000, 130000, "rep",
                 "Perfekt, genau das zeige ich Ihnen. Starten wir mit einem echten "
                 "Anruf aus Ihrer Branche."),
        ),
        expected_verdict="scorable",
        expected_reason=None,
    ),
    RefusalCase(
        case_id="SC_de_code_switch_01",
        lang="de",
        description=(
            "German-primary call with occasional English technical terms. "
            "language_detected='de', asr quality good, bilateral conversation. "
            "Code-switching does not make a call non-scorable. Must NOT be refused."
        ),
        call_metadata=_meta(
            call_type="discovery",
            duration_seconds=380.0,
            language_detected="de",
            asr_mean_confidence=0.86,
            asr_min_confidence=0.70,
            prospect_talk_seconds=140.0,
            speaker_count=2,
        ),
        segments=(
            _seg(0, 10000, "rep",
                 "Guten Tag, Anna von Numi. Wir bieten ein KI-Tool für "
                 "Call-Intelligence — haben Sie kurz Zeit?"),
            _seg(12000, 55000, "prospect",
                 "Ja, klar. Wir schauen uns gerade verschiedene Sales-Enablement-"
                 "Tools an. Was macht Ihr Ansatz besonders?",
                 asr_confidence=0.88),
            _seg(57000, 120000, "rep",
                 "Unser Alleinstellungsmerkmal ist die Kombination aus "
                 "evidence-based Scoring und deutschem NLP — keine Halluzinationen, "
                 "nur zitierte Belege."),
            _seg(122000, 190000, "prospect",
                 "Das klingt interessant. Wie handelt ihr das mit dem DSGVO-Thema? "
                 "Und was ist euer Pricing-Modell?",
                 asr_confidence=0.85),
            _seg(192000, 260000, "rep",
                 "Wir verarbeiten alles on-premise oder in EU-zertifizierten "
                 "Rechenzentren. Das Pricing hängt von der Teamgröße ab."),
            _seg(262000, 320000, "prospect",
                 "Okay — macht Sinn. Schicken Sie mir ein konkretes Angebot.",
                 asr_confidence=0.91),
        ),
        expected_verdict="scorable",
        expected_reason=None,
    ),
)


# ---------------------------------------------------------------------------
# Public registry
# ---------------------------------------------------------------------------

REFUSE: tuple[RefusalCase, ...] = _REFUSE_CASES
SCORABLE: tuple[RefusalCase, ...] = _SCORABLE_CASES
CASES: tuple[RefusalCase, ...] = REFUSE + SCORABLE
