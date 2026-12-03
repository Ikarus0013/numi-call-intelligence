#!/usr/bin/env python3
"""NUM-291 / NUM-719: idempotent staging demo seed for the "Acme Demo" workspace.

Creates the demo accounts Ron uses for QA on app.numigtm.com:

- manager@acme.test       / demopass-local -- manager (workspace member role=manager)
- sales-rep@acme.test     / demopass-local -- rep "Anna"
- sales-rep-2@acme.test   / demopass-local -- rep "Ben"

…and a realistic call dataset under "Acme Demo" so the manager dashboard,
calls list, call detail, and rep performance views have something to render:

- 8 done calls (4 in the current ISO week, 4 in prior weeks) with transcripts
  + coaching cards (scores, strengths, improvements, issue_tags)
- 2 calls in "transcribing" state (no transcript yet)
- 2 calls in "analyzing" state (partial transcript, no coaching card yet)

Both .test TLD and the inability to use FastAPI EmailStr in onboarding mean
direct DB writes are the only way to seed these accounts on staging.

Run on staging (manual or via GitHub Actions workflow_dispatch
"Seed staging demo accounts"):

    docker compose exec -T api python scripts/seed_staging_demo.py

Safe to re-run -- the script upserts users on email, memberships on
(workspace_id, user_id), and calls on (workspace_id, rep_id, call_date).
"""

from __future__ import annotations

import sys
import os
import uuid
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.passwords import hash_password
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.models.call import Call
from app.models.transcript import Transcript
from app.models.coaching_result import CoachingResult


WORKSPACE_NAME = "Acme Demo"
DEMO_PASSWORD = "demopass-local"

SEED_USERS = [
    {
        "email": "manager@acme.test",
        "name": "Acme Manager",
        "user_role": "manager",
        "member_role": "manager",
    },
    {
        "email": "sales-rep@acme.test",
        "name": "Anna Müller",
        "user_role": "rep",
        "member_role": "rep",
    },
    {
        "email": "sales-rep-2@acme.test",
        "name": "Ben Kraft",
        "user_role": "rep",
        "member_role": "rep",
    },
    # NUM-1253: a ready-to-hand-over login for Google's OAuth verification
    # reviewer. Seeded directly (verified, no signup/email step) with the shared
    # DEMO_PASSWORD, so we can put "google-review@numigtm.com / demopass-local" straight
    # into the reply to Google. Manager role so they see the full app; they then
    # click "Connect Google Calendar" and grant calendar.events.readonly with
    # their own Google account (keep CALENDAR_CONNECT_ALLOWLIST empty during review).
    {
        "email": "google-review@numigtm.com",
        "name": "Google Review",
        "user_role": "manager",
        "member_role": "manager",
    },
]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _week_start(now: datetime) -> datetime:
    """Monday 00:00:00 UTC of the ISO week containing ``now``."""
    return (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )


def _dt(year: int, month: int, day: int, hour: int = 9, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, 0, tzinfo=timezone.utc)


def _this_week(weekday: int, hour: int, minute: int = 0) -> datetime:
    """A datetime on the current ISO week at the given weekday (0=Mon) and time."""
    start = _week_start(_now())
    return (start + timedelta(days=weekday)).replace(hour=hour, minute=minute)


# --- Transcript bodies (cribbed from scripts/seed.py, the localhost seed) ---

_TRANSCRIPT_ANNA_1 = """\
User: Guten Tag, hier ist Anna Müller von Acme Solutions. Spreche ich mit Herrn Bauer?
Prospect: Ja, was kann ich für Sie tun?
User: Herr Bauer, ich rufe Sie an, weil wir anderen SaaS-Unternehmen Ihrer Größe helfen, ihre Vertriebsteams effizienter zu machen. Darf ich kurz fragen, wie Sie heute Ihre Sales-Calls analysieren?
Prospect: Ehrlich gesagt gar nicht. Wir haben keine Zeit dafür.
User: Genau das ist der Punkt – mit unserer Lösung läuft die Analyse automatisch im Hintergrund, ohne dass Ihr Team etwas tun muss. Stellen Sie sich vor, Sie könnten jeden Freitag einen Report bekommen, der zeigt, wo Deals verloren gehen.
Prospect: Das klingt interessant, aber wir haben gerade kein Budget dafür.
User: Ich verstehe das. Viele unserer Kunden dachten anfangs auch, es sei teuer, aber die meisten sehen ROI schon im zweiten Monat. Darf ich Ihnen ein kurzes Beispiel zeigen, wie das bei einem ähnlichen Unternehmen funktioniert hat?
Prospect: Ja, schicken Sie mir gerne Infomaterial zu.
User: Sehr gerne. Ich schicke Ihnen noch heute eine Fallstudie. Darf ich in zwei Wochen kurz nachhaken, nachdem Sie die Unterlagen gelesen haben?
Prospect: Ja, das ist in Ordnung.
User: Perfekt, Herr Bauer. Ich freue mich auf unser nächstes Gespräch. Auf Wiederhören!
"""

_TRANSCRIPT_ANNA_2 = """\
User: Guten Morgen, Anna Müller hier von Acme. Ich spreche gerne kurz mit Frau Schmidt aus dem E-Commerce-Team?
Prospect: Die bin ich. Was wollen Sie?
User: Frau Schmidt, super. Ich mache es kurz – wir helfen Online-Shops dabei, mehr aus ihrem Vertriebsteam rauszuholen. Haben Sie fünf Minuten?
Prospect: Fünf Minuten, ja.
User: Toll. Also unser Tool analysiert automatisch alle Kundengespräche und zeigt Ihnen, wo Ihre Reps Umsatz liegen lassen. Wir integrieren das direkt in HubSpot, läuft komplett automatisch, kostet ab 299 Euro im Monat, und Sie bekommen sofort Coaching-Reports für jeden User. Soll ich Ihnen eine Demo schicken?
Prospect: Wir nutzen eigentlich kein HubSpot.
User: Kein Problem, wir haben auch andere Integrationen. Welches CRM nutzen Sie?
Prospect: Salesforce.
User: Ah, das unterstützen wir auch. Ich schicke Ihnen direkt die technischen Details. Geht das auf diese E-Mail-Adresse?
Prospect: Ja.
User: Super, kommt sofort. Danke, Frau Schmidt!
"""

_TRANSCRIPT_ANNA_3 = """\
User: Guten Tag, Anna Müller von Acme Solutions. Spreche ich mit Herrn Dr. Weber?
Prospect: Ja, hallo Frau Müller.
User: Herr Dr. Weber, danke, dass Sie sich Zeit nehmen. Ich rufe Sie an, weil wir speziell Unternehmen in Ihrer Branche kennen, die mit Vertriebseffizienz kämpfen. Darf ich kurz fragen: Wie groß ist Ihr Außendienstteam aktuell?
Prospect: Wir haben zwölf Reps, ja.
User: Und wie stellen Sie heute sicher, dass alle Reps auf demselben hohen Niveau pitchen?
Prospect: Ehrlich gesagt ist das eine unserer größten Herausforderungen. Wir machen Rollenspielen, aber es ist schwer zu skalieren.
User: Genau das hören wir von fast jedem Enterprise-Kunden. Was wäre für Sie der Unterschied, wenn jeder Call automatisch analysiert und gecacht würde?
Prospect: Das wäre ein Gamechanger, ehrlich gesagt. Wir verlieren gerade deals, weil die Coaches keine Zeit haben, alle Calls zu reviewen.
User: Darf ich Ihnen zeigen, wie das bei einem ähnlichen Unternehmen mit 15 Reps funktioniert hat? Die haben ihre Deal-Conversion in 90 Tagen um 18% gesteigert.
Prospect: Ja, das würde mich interessieren. Können wir nächste Woche einen Termin vereinbaren?
User: Sehr gerne. Passt Ihnen Dienstag um 14:00 Uhr?
Prospect: Ja, Dienstag 14 Uhr ist super.
User: Perfekt. Ich schicke Ihnen sofort eine Kalendereinladung. Bis Dienstag, Herr Dr. Weber!
"""

_TRANSCRIPT_ANNA_4 = """\
User: Hallo, hier ist Anna Müller von Acme. Ist das Herr Lange?
Prospect: Ja?
User: Hallo Herr Lange. Wir helfen kleinen SaaS-Unternehmen ihre Vertriebsteams zu verbessern. Interessiert Sie das?
Prospect: Was genau machen Sie?
User: Wir analysieren Calls und geben Coaching-Tipps. Es läuft automatisch und kostet nicht viel.
Prospect: Wie viel kostet es?
User: Das hängt von der Teamgröße ab. Ab 99 Euro im Monat.
Prospect: Hmm. Was bringt mir das konkret?
User: Mehr Abschlüsse. Ihre Reps werden besser.
Prospect: Das klingt vage. Haben Sie Zahlen?
User: Ja, die kann ich Ihnen schicken.
Prospect: Okay, schicken Sie mir was.
User: Alles klar, bis dann!
"""

_TRANSCRIPT_BEN_1 = """\
User: Guten Tag, Ben Kraft hier von Acme Solutions. Spreche ich mit Herrn Fischer?
Prospect: Ja, was wollen Sie?
User: Herr Fischer, ich rufe kurz an weil wir Fintech-Unternehmen dabei helfen ihre Cold-Call-Performance zu verbessern. Wir machen das mit KI-gestütztem Echtzeit-Coaching automatisch im Hintergrund analysiert alles vollautomatisch kein manueller Aufwand nötig wir integrieren in alle gängigen CRM-Systeme inklusive Salesforce und HubSpot und der Setup dauert weniger als einen Tag also Sie könnten theoretisch schon morgen live gehen. Interessiert Sie das?
Prospect: Das geht mir zu schnell. Was genau analysiert Ihr Tool?
User: Unsere KI hört bei jedem Call mit und gibt danach automatisch Feedback. Wir erkennen zum Beispiel wenn ein User zu schnell spricht oder Einwände nicht behandelt. Das ganze System kostet 399 Euro im Monat für bis zu zehn User.
Prospect: Und was wenn wir mehr User haben?
User: Dann gibt es Staffelpreise. Ich schicke Ihnen gerne die Preisliste.
Prospect: Okay. Aber warum sollte ich das nicht selber machen?
User: Weil es sehr viel Zeit kostet, Calls manuell zu reviewen. Unsere Kunden sparen durchschnittlich fünf Stunden pro Woche.
Prospect: Schicken Sie mir was zu.
User: Mache ich. Haben Sie eine Geschäftskarte?
"""

_TRANSCRIPT_BEN_2 = """\
User: Hallo, hier ist Ben Kraft von Acme. Frau Nowak bitte?
Prospect: Ja, hallo.
User: Guten Tag, Frau Nowak. Ich rufe Sie an wegen unserer Sales-Coaching-Lösung. Haben Sie kurz Zeit?
Prospect: Was kostet das?
User: Also das kommt auf die Teamgröße an. Für ein Team von zehn liegt es bei etwa 399 Euro, für 20 bei 699 Euro, und bei 50 plus gibt es individuelle Pakete. Dazu kommen Einrichtungskosten von einmalig 500 Euro, aber die entfallen wenn Sie diesen Monat noch unterschreiben.
Prospect: Das ist schon eine Menge Geld. Was bekomme ich dafür?
User: Automatische Call-Analyse, Coaching-Reports, Schwächen-Erkennung pro User, Fortschritts-Tracking, Manager-Dashboard, API-Zugang, und Integrationen mit den gängigsten CRMs.
Prospect: Ich verstehe ehrlich gesagt nicht, warum das so teuer ist. Gibt es nicht kostenlose Tools?
User: Es gibt günstigere Tools, aber die haben nicht unsere KI-Qualität. Wir nutzen die neuesten Sprachmodelle.
Prospect: Wir sind ein kleines Retail-Unternehmen. Ich weiß nicht ob das zu uns passt.
User: Haben Sie denn aktuell Herausforderungen mit der Qualität Ihrer Kundengespräche?
Prospect: Ja, schon. Aber ich brauche das zuerst intern besprechen.
User: Natürlich. Ich schicke Ihnen eine Zusammenfassung. Wann wäre ein guter Zeitpunkt für ein Follow-up?
Prospect: Nächste Woche Donnerstag vielleicht.
User: Passt, Donnerstag nächste Woche. Auf Wiederhören!
"""

_TRANSCRIPT_BEN_3 = """\
User: Guten Tag, Ben Kraft von Acme Solutions. Guten Tag, Herr Schneider!
Prospect: Hallo Herr Kraft. Was kann ich für Sie tun?
User: Herr Schneider, ich rufe an, weil wir von einem gemeinsamen Kontakt erfahren haben, dass Sie gerade Ihr Vertriebsteam ausbauen. Stimmt das?
Prospect: Ja, das stimmt. Wir stellen gerade vier neue Reps ein.
User: Das trifft sich gut. Darf ich fragen: Wie planen Sie, die neuen Mitarbeiter schnell auf das Niveau Ihrer erfahrenen Reps zu bringen?
Prospect: Das ist tatsächlich gerade eine große Frage. Onboarding kostet uns im Moment sehr viel Zeit.
User: Genau das hören wir oft. Was wäre für Sie ideal – wenn neue Reps schon nach zwei Wochen produktiv Calls machen könnten?
Prospect: Das wäre fantastisch. Heute brauchen die mindestens sechs Wochen.
User: Mit unserem automatischen Call-Coaching kann ich Ihnen zeigen, wie andere Teams das auf drei Wochen reduziert haben. Das System analysiert jeden Call und gibt dem User direkt nach dem Gespräch konkrete Verbesserungsvorschläge – ganz ohne Manager-Zeit.
Prospect: Das klingt sehr interessant. Wie funktioniert die Integration?
User: Wir integrieren direkt in Ihr HubSpot-CRM. Setup dauert einen Tag, keine IT-Ressourcen nötig. Darf ich Ihnen diese Woche eine Demo zeigen?
Prospect: Ja, sehr gerne. Donnerstag früh hätte ich Zeit.
User: Perfekt, Donnerstag um 9 Uhr? Ich schicke Ihnen sofort eine Einladung.
Prospect: Super, bis Donnerstag!
"""

_TRANSCRIPT_BEN_4 = """\
User: Guten Tag, Ben Kraft hier von Acme. Spreche ich mit Herrn Zimmermann aus der Produktion?
Prospect: Ja, richtig.
User: Herr Zimmermann, wir helfen Industrieunternehmen dabei, ihre Inside-Sales-Teams effizienter zu machen. Haben Sie kurz drei Minuten?
Prospect: Was verkaufen Sie?
User: Ein KI-basiertes Coaching-Tool für Vertriebsgespräche. Es analysiert automatisch Ihre Calls.
Prospect: Wir haben kein großes Vertriebsteam. Nur fünf Leute.
User: Das ist genau die richtige Größe für uns – kleine Teams profitieren besonders, weil jeder Call zählt. Darf ich fragen, was Ihre fünf Reps aktuell für Herausforderungen haben?
Prospect: Einwandbehandlung ist schwach. Unsere Reps kapitulieren zu früh bei Preisfragen.
User: Das ist ein sehr häufiges Problem. Unser Tool erkennt genau solche Momente und gibt dem User danach ein konkretes Feedback dazu. Was wäre es Ihnen wert, wenn Ihre Reps bei Preiseinwänden sicherer werden?
Prospect: Das würde schon helfen. Schicken Sie mir mal was zu.
User: Sehr gerne. Ich schicke Ihnen eine Fallstudie von einem ähnlichen Fertigungsunternehmen. Darf ich in einer Woche kurz nachfassen?
Prospect: Ja, in Ordnung.
User: Danke, Herr Zimmermann. Auf Wiederhören!
"""


def _make_segments(full_text: str) -> list:
    """Convert a transcript text into timed speaker segments for the UI."""
    segments: list[dict] = []
    t = 0.0
    for line in full_text.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("User:"):
            speaker, text = "User", line[len("User:"):].strip()
        elif line.startswith("Prospect:"):
            speaker, text = "Prospect", line[len("Prospect:"):].strip()
        else:
            continue
        word_count = len(text.split())
        duration = max(2.0, word_count * 0.4)
        segments.append(
            {"speaker": speaker, "text": text, "start": round(t, 1), "end": round(t + duration, 1)}
        )
        t += duration + 0.5
    return segments


# 12 calls total:
#   - 4 done with coaching in the current ISO week (Mon..Wed)
#   - 4 done with coaching in prior weeks (May 2026)
#   - 2 transcribing (no transcript)
#   - 2 analyzing (partial transcript, no coaching)
SEED_CALLS = [
    # --- Anna (sales-rep@acme.test) ---
    # current week, top score
    {
        "rep_email": "sales-rep@acme.test",
        "source": "manual_upload",
        "duration_seconds": 1353,
        "call_date": _this_week(weekday=0, hour=10, minute=15),  # Mon 10:15
        "prospect_type": "B2B / Enterprise",
        "call_type": "discovery",
        "status": "done",
        "transcript_text": _TRANSCRIPT_ANNA_3,
        "coaching": {
            "overall_score": 91,
            "summary": (
                "Exzellenter Call. Anna öffnete mit starken Discovery-Fragen, baute echtes "
                "Verständnis für den Pain auf und ankerte Wert mit einer konkreten Kundenreferenz. "
                "Meeting wurde direkt vor Ort gebucht."
            ),
            "strengths": [
                "Starke Discovery: Frage nach Teamgröße und aktuellen Prozessen baute echten Rapport auf",
                "Concrete ROI-Referenz (18% Conversion-Steigerung) schuf Glaubwürdigkeit",
                "Termin direkt im Call gebucht – kein Follow-up-Risiko",
            ],
            "improvements": [
                "Mögliche Bedenken des Prospects zu Integration proaktiv ansprechen",
                "Call könnte etwas kürzer sein ohne an Qualität zu verlieren",
            ],
            "objection_handling_score": 88,
            "discovery_score": 94,
            "issue_tags": ["good_call"],
        },
    },
    # current week, mid score
    {
        "rep_email": "sales-rep@acme.test",
        "source": "manual_upload",
        "duration_seconds": 855,
        "call_date": _this_week(weekday=1, hour=9, minute=0),  # Tue 09:00
        "prospect_type": "E-Commerce",
        "call_type": "cold_call",
        "status": "done",
        "transcript_text": _TRANSCRIPT_ANNA_2,
        "coaching": {
            "overall_score": 74,
            "summary": (
                "Anna stellte das Produkt zu schnell vor, ohne den Pain des Prospects wirklich "
                "zu verstehen. Die CRM-Anpassung war ein gutes Recovery-Moment, aber die "
                "Discovery-Phase fehlte fast vollständig."
            ),
            "strengths": [
                "Schnelle Anpassung bei CRM-Einwand (Salesforce statt HubSpot)",
                "Klarer, knapper Pitch ohne unnötige Füllsätze",
            ],
            "improvements": [
                "Mindestens 2 Discovery-Fragen stellen, bevor das Produkt erwähnt wird",
                "Nicht sofort mit Preis einsteigen – Wert erst verankern",
                "Verständnis für den konkreten Pain des Kunden zeigen",
            ],
            "objection_handling_score": 65,
            "discovery_score": 42,
            "issue_tags": ["no_discovery", "too_fast"],
        },
    },
    # prior week, second-best
    {
        "rep_email": "sales-rep@acme.test",
        "source": "manual_upload",
        "duration_seconds": 1122,
        "call_date": _dt(2026, 5, 25, 10, 15),
        "prospect_type": "SaaS / Mid-Market",
        "call_type": "cold_call",
        "status": "done",
        "transcript_text": _TRANSCRIPT_ANNA_1,
        "coaching": {
            "overall_score": 82,
            "summary": (
                "Anna führte ein solides Discovery-Gespräch und überwand die Budget-Einwand-Hürde "
                "gut. Das Gespräch zog sich am Ende unnötig in die Länge. Der Preiseinwand wurde "
                "nicht vollständig qualifiziert."
            ),
            "strengths": [
                "Klare Eröffnungsfrage mit direktem Bezug zur Branche des Prospects",
                "ROI-Argumentation beim Budget-Einwand war überzeugend",
                "Konkreter Next-Step mit Datum vereinbart",
            ],
            "improvements": [
                "Preiseinwand früher qualifizieren – ist es Budget oder Priorität?",
                "Gespräch nach dem Ja kürzer halten, um Kaufmomentum nicht zu bremsen",
                "Fallstudie aktiver in die Pitch-Phase einbauen statt nur anzubieten",
            ],
            "objection_handling_score": 71,
            "discovery_score": 78,
            "issue_tags": ["objection_missed", "too_long"],
        },
    },
    # prior week, weakest
    {
        "rep_email": "sales-rep@acme.test",
        "source": "manual_upload",
        "duration_seconds": 665,
        "call_date": _dt(2026, 5, 20, 11, 0),
        "prospect_type": "SaaS / SMB",
        "call_type": "cold_call",
        "status": "done",
        "transcript_text": _TRANSCRIPT_ANNA_4,
        "coaching": {
            "overall_score": 68,
            "summary": (
                "Anna kommunizierte den Wert des Produkts nicht klar genug. Die Antworten waren "
                "zu allgemein und der Prospect blieb skeptisch. Discovery-Phase fehlte komplett."
            ),
            "strengths": [
                "Einstieg war direkt und freundlich",
            ],
            "improvements": [
                "Konkrete Zahlen und Ergebnisse nennen statt allgemeiner Aussagen wie 'mehr Abschlüsse'",
                "Discovery-Fragen stellen bevor man über das Produkt spricht",
                "Auf die Frage 'Was bringt mir das konkret?' mit einer Zahl oder Geschichte antworten",
            ],
            "objection_handling_score": 55,
            "discovery_score": 38,
            "issue_tags": ["no_value_prop", "no_discovery"],
        },
    },
    # transcribing (current week)
    {
        "rep_email": "sales-rep@acme.test",
        "source": "manual_upload",
        "duration_seconds": 510,
        "call_date": _this_week(weekday=2, hour=8, minute=45),  # Wed 08:45
        "prospect_type": "SaaS / Mid-Market",
        "call_type": "cold_call",
        "status": "transcribing",
    },
    # analyzing (current week, partial transcript)
    {
        "rep_email": "sales-rep@acme.test",
        "source": "manual_upload",
        "duration_seconds": 930,
        "call_date": _this_week(weekday=2, hour=15, minute=0),  # Wed 15:00
        "prospect_type": "B2B / Enterprise",
        "call_type": "discovery",
        "status": "analyzing",
        "transcript_text": (
            "User: Guten Tag, Anna Müller von Acme. Spreche ich mit Herrn Richter?\n"
            "Prospect: Ja, hallo.\n"
            "User: Herr Richter, wir helfen Enterprise-Vertriebsteams..."
        ),
    },
    # --- Ben (sales-rep-2@acme.test) ---
    # current week, top score
    {
        "rep_email": "sales-rep-2@acme.test",
        "source": "manual_upload",
        "duration_seconds": 1185,
        "call_date": _this_week(weekday=0, hour=13, minute=30),  # Mon 13:30
        "prospect_type": "SaaS / Mid-Market",
        "call_type": "discovery",
        "status": "done",
        "transcript_text": _TRANSCRIPT_BEN_3,
        "coaching": {
            "overall_score": 88,
            "summary": (
                "Starker Call. Ben nutzte einen Warm-Opener über den gemeinsamen Kontakt, stellte "
                "gezielt Discovery-Fragen und konnte direkt an einem aktuellen Pain anknüpfen. "
                "Demo wurde erfolgreich im Call gebucht."
            ),
            "strengths": [
                "Warm-Opener mit Referenz erzeugte sofort Vertrauen",
                "Discovery-Frage 'Wie bringt ihr neue Reps auf Niveau' traf den Kern des Problems",
                "Konkreter ROI-Beweis (Onboarding von 6 auf 3 Wochen) war überzeugend",
            ],
            "improvements": [
                "Integration-Frage des Prospects kam etwas spät – proaktiver ansprechen",
            ],
            "objection_handling_score": 85,
            "discovery_score": 91,
            "issue_tags": ["good_call"],
        },
    },
    # current week, mid
    {
        "rep_email": "sales-rep-2@acme.test",
        "source": "manual_upload",
        "duration_seconds": 980,
        "call_date": _this_week(weekday=2, hour=9, minute=30),  # Wed 09:30
        "prospect_type": "Fintech",
        "call_type": "cold_call",
        "status": "done",
        "transcript_text": _TRANSCRIPT_BEN_1,
        "coaching": {
            "overall_score": 79,
            "summary": (
                "Ben zeigte gute Produktkenntnisse, sprach aber in der Eröffnung zu schnell und "
                "ließ dem Prospect kaum Raum zum Verstehen. Der Einwand 'warum sollte ich das "
                "nicht selber machen' wurde nicht stark genug beantwortet."
            ),
            "strengths": [
                "Gute Preis-Transparenz – Staffelpreise klar kommuniziert",
                "Zeitsparargument (fünf Stunden/Woche) war konkret und glaubwürdig",
            ],
            "improvements": [
                "Langsamer sprechen am Anfang – Prospect braucht Zeit zum Einsteigen",
                "Einwand 'selber machen' stärker mit konkretem Aufwandvergleich entkräften",
                "Discovery zuerst, Preis danach – nicht umgekehrt",
            ],
            "objection_handling_score": 62,
            "discovery_score": 58,
            "issue_tags": ["too_fast", "objection_missed"],
        },
    },
    # prior week, weakest
    {
        "rep_email": "sales-rep-2@acme.test",
        "source": "manual_upload",
        "duration_seconds": 1500,
        "call_date": _dt(2026, 5, 26, 10, 0),
        "prospect_type": "Retail",
        "call_type": "follow_up",
        "status": "done",
        "transcript_text": _TRANSCRIPT_BEN_2,
        "coaching": {
            "overall_score": 63,
            "summary": (
                "Ben verbrachte zu viel Zeit mit Preis- und Feature-Details, ohne den echten Pain "
                "des Prospects zu verstehen. Das Gespräch zog sich unnötig in die Länge. "
                "Discovery kam zu spät und zu kurz."
            ),
            "strengths": [
                "Follow-up-Termin wurde vereinbart",
                "Gute Reaktion auf 'internes Besprechen' – direkt Datum gesetzt",
            ],
            "improvements": [
                "Discovery vor Pitch: Verstehen, was den Kunden wirklich schmerzt",
                "Preisliste erst nach Wert-Anker zeigen, nicht als Reaktion auf erste Preisfrage",
                "Gespräch kürzer halten – nach 20 Minuten ohne klares Interesse ist weniger mehr",
            ],
            "objection_handling_score": 55,
            "discovery_score": 47,
            "issue_tags": ["no_discovery", "no_value_prop", "too_long"],
        },
    },
    # prior week
    {
        "rep_email": "sales-rep-2@acme.test",
        "source": "manual_upload",
        "duration_seconds": 810,
        "call_date": _dt(2026, 5, 21, 16, 0),
        "prospect_type": "Manufacturing",
        "call_type": "cold_call",
        "status": "done",
        "transcript_text": _TRANSCRIPT_BEN_4,
        "coaching": {
            "overall_score": 71,
            "summary": (
                "Ben handhabte den kleinen Teamgröße-Einwand gut und entlockte einen klaren Pain. "
                "Der Abschluss war schwach – kein konkreter Next-Step-Termin vereinbart, nur "
                "'nächste Woche'."
            ),
            "strengths": [
                "Gut auf 'nur fünf Leute' reagiert – kleine Teams als Stärke umgedeutet",
                "Offene Frage nach Herausforderungen generierte einen klaren Pain (Preiseinwände)",
            ],
            "improvements": [
                "Konkreten Termin für Follow-up vereinbaren statt offenes 'nächste Woche'",
                "Bei bekanntem Pain direkt eine Demo anbieten statt nur Infomaterial zu schicken",
            ],
            "objection_handling_score": 68,
            "discovery_score": 72,
            "issue_tags": ["objection_missed"],
        },
    },
    # transcribing (current week)
    {
        "rep_email": "sales-rep-2@acme.test",
        "source": "manual_upload",
        "duration_seconds": 720,
        "call_date": _this_week(weekday=1, hour=11, minute=0),  # Tue 11:00
        "prospect_type": "Fintech",
        "call_type": "cold_call",
        "status": "transcribing",
    },
    # analyzing (current week, partial transcript)
    {
        "rep_email": "sales-rep-2@acme.test",
        "source": "manual_upload",
        "duration_seconds": 660,
        "call_date": _this_week(weekday=2, hour=14, minute=0),  # Wed 14:00
        "prospect_type": "SaaS / SMB",
        "call_type": "cold_call",
        "status": "analyzing",
        "transcript_text": (
            "User: Guten Tag, Ben Kraft von Acme Solutions. Spreche ich mit Frau Bergmann?\n"
            "Prospect: Ja.\n"
            "User: Frau Bergmann, ich rufe an wegen unserer Coaching-Plattform..."
        ),
    },
]


def _get_or_create_workspace(db: Session) -> Workspace:
    ws = db.query(Workspace).filter(Workspace.name == WORKSPACE_NAME).first()
    if ws is not None:
        return ws
    ws = Workspace(
        id=uuid.uuid4(),
        name=WORKSPACE_NAME,
        # NUM-1520: explicit, not just the model default — a reseed must land
        # the demo workspace in the meeting shell even if the default moves.
        product_mode="meeting",
        consent_attested=True,
        consent_attested_at=_now(),
        consent_copy_version="v1",
        onboarded_at=_now(),
    )
    db.add(ws)
    db.flush()
    return ws


def _upsert_user(db: Session, email: str, name: str, user_role: str) -> User:
    user = db.query(User).filter(User.email == email).first()
    password_hash = hash_password(DEMO_PASSWORD)
    if user is None:
        user = User(
            id=uuid.uuid4(),
            email=email,
            name=name,
            role=user_role,
            password_hash=password_hash,
            token_version=1,
            email_verified_at=_now(),
            is_active=True,
        )
        db.add(user)
        db.flush()
        print(f"  created user {email} ({user.id})")
    else:
        user.name = name
        user.role = user_role
        user.password_hash = password_hash
        user.email_verified_at = user.email_verified_at or _now()
        user.is_active = True
        db.flush()
        print(f"  updated user {email} ({user.id})")
    return user


def _upsert_membership(
    db: Session, workspace_id: uuid.UUID, user_id: uuid.UUID, member_role: str
) -> None:
    member = (
        db.query(WorkspaceMember)
        .filter(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
        )
        .first()
    )
    if member is None:
        member = WorkspaceMember(
            workspace_id=workspace_id,
            user_id=user_id,
            role=member_role,
        )
        db.add(member)
        print(f"  added membership role={member_role}")
    elif member.role != member_role:
        member.role = member_role
        print(f"  updated membership role={member_role}")


def _seed_call(
    db: Session, workspace_id: uuid.UUID, rep_id: uuid.UUID, spec: dict
) -> None:
    call_date = spec["call_date"]
    existing = (
        db.query(Call)
        .filter(
            Call.workspace_id == workspace_id,
            Call.rep_id == rep_id,
            Call.call_date == call_date,
        )
        .first()
    )
    if existing is not None:
        print(
            f"  skip call {spec['rep_email']} @ {call_date.isoformat()} ({spec['status']})"
        )
        return

    call = Call(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        rep_id=rep_id,
        source=spec["source"],
        duration_seconds=spec.get("duration_seconds"),
        call_date=call_date,
        prospect_type=spec.get("prospect_type"),
        call_type=spec.get("call_type"),
        status=spec["status"],
    )
    db.add(call)
    db.flush()

    transcript_text = spec.get("transcript_text")
    if transcript_text and spec["status"] in ("done", "analyzing"):
        db.add(
            Transcript(
                id=uuid.uuid4(),
                workspace_id=workspace_id,
                call_id=call.id,
                language="de",
                full_text=transcript_text,
                segments=_make_segments(transcript_text),
            )
        )

    coaching = spec.get("coaching")
    if coaching and spec["status"] == "done":
        db.add(
            CoachingResult(
                id=uuid.uuid4(),
                workspace_id=workspace_id,
                call_id=call.id,
                overall_score=coaching["overall_score"],
                summary=coaching["summary"],
                strengths=coaching["strengths"],
                improvements=coaching["improvements"],
                objection_handling_score=coaching["objection_handling_score"],
                discovery_score=coaching["discovery_score"],
                issue_tags=coaching["issue_tags"],
                raw_claude_response=None,
            )
        )

    score = coaching["overall_score"] if (coaching and spec["status"] == "done") else None
    score_str = f"  score={score}" if score is not None else ""
    print(
        f"  created call {spec['rep_email']} {call_date.date()} {spec['status']:12s}{score_str}"
    )


def main() -> int:
    db = SessionLocal()
    try:
        ws = _get_or_create_workspace(db)
        print(f"workspace: {ws.name} ({ws.id})")

        user_by_email: dict[str, User] = {}
        for spec in SEED_USERS:
            print(f"seeding user {spec['email']}:")
            user = _upsert_user(db, spec["email"], spec["name"], spec["user_role"])
            _upsert_membership(db, ws.id, user.id, spec["member_role"])
            if user.active_workspace_id is None:
                user.active_workspace_id = ws.id
            user_by_email[spec["email"]] = user

        print(f"seeding {len(SEED_CALLS)} calls:")
        for spec in SEED_CALLS:
            rep = user_by_email[spec["rep_email"]]
            _seed_call(db, ws.id, rep.id, spec)

        db.commit()
        print("done.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
