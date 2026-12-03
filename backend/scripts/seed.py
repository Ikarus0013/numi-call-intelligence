#!/usr/bin/env python3
"""Seed script: creates 1 manager + 2 reps and demo call records for local dev / demo.

Run inside the API container:
    docker compose exec backend python scripts/seed.py

To reset and reseed from scratch:
    docker compose exec backend alembic downgrade base
    docker compose exec backend alembic upgrade head
    docker compose exec backend python scripts/seed.py
"""

import sys
import os
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import bcrypt as _bcrypt
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.models.call import Call
from app.models.transcript import Transcript
from app.models.coaching_result import CoachingResult


def _hash(password: str) -> str:
    return _bcrypt.hashpw(password.encode(), _bcrypt.gensalt()).decode()


def _dt(date_str: str) -> datetime:
    return datetime.fromisoformat(date_str).replace(tzinfo=timezone.utc)


SEED_USERS = [
    {"email": "manager@acme.de", "name": "Manager Demo", "role": "manager", "password": "demopass-local"},
    {"email": "anna@acme.de", "name": "Anna Müller", "role": "rep", "password": "demopass-local"},
    {"email": "ben@acme.de", "name": "Ben Kraft", "role": "rep", "password": "demopass-local"},
]

# Realistic German B2B cold-call transcripts (abbreviated for seed data)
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
    segments = []
    t = 0
    for line in full_text.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("User:"):
            speaker, text = "User", line[4:].strip()
        elif line.startswith("Prospect:"):
            speaker, text = "Prospect", line[9:].strip()
        else:
            continue
        word_count = len(text.split())
        duration = max(2, word_count * 0.4)
        segments.append({"speaker": speaker, "text": text, "start": round(t, 1), "end": round(t + duration, 1)})
        t += duration + 0.5
    return segments


SEED_CALLS = [
    # --- Anna Müller ---
    {
        "rep_email": "anna@acme.de",
        "source": "manual_upload",
        "duration_seconds": 1122,
        "call_date": "2026-05-10T10:15:00",
        "prospect_type": "SaaS / Mid-Market",
        "call_type": "cold_call",
        "status": "done",
        "transcript_text": _TRANSCRIPT_ANNA_1,
        "coaching": {
            "overall_score": 82,
            "summary": "Anna führte ein solides Discovery-Gespräch und überwand die Budget-Einwand-Hürde gut. Das Gespräch zog sich am Ende unnötig in die Länge. Der Preiseinwand wurde nicht vollständig qualifiziert.",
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
    {
        "rep_email": "anna@acme.de",
        "source": "manual_upload",
        "duration_seconds": 855,
        "call_date": "2026-05-08T09:00:00",
        "prospect_type": "E-Commerce",
        "call_type": "cold_call",
        "status": "done",
        "transcript_text": _TRANSCRIPT_ANNA_2,
        "coaching": {
            "overall_score": 74,
            "summary": "Anna stellte das Produkt zu schnell vor, ohne den Pain des Prospects wirklich zu verstehen. Die CRM-Anpassung war ein gutes Recovery-Moment, aber die Discovery-Phase fehlte fast vollständig.",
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
    {
        "rep_email": "anna@acme.de",
        "source": "manual_upload",
        "duration_seconds": 1353,
        "call_date": "2026-05-06T14:30:00",
        "prospect_type": "B2B / Enterprise",
        "call_type": "discovery",
        "status": "done",
        "transcript_text": _TRANSCRIPT_ANNA_3,
        "coaching": {
            "overall_score": 91,
            "summary": "Exzellenter Call. Anna öffnete mit starken Discovery-Fragen, baute echtes Verständnis für den Pain auf und ankerte Wert mit einer konkreten Kundenreferenz. Meeting wurde direkt vor Ort gebucht.",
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
    {
        "rep_email": "anna@acme.de",
        "source": "manual_upload",
        "duration_seconds": 665,
        "call_date": "2026-05-04T11:00:00",
        "prospect_type": "SaaS / SMB",
        "call_type": "cold_call",
        "status": "done",
        "transcript_text": _TRANSCRIPT_ANNA_4,
        "coaching": {
            "overall_score": 68,
            "summary": "Anna kommunizierte den Wert des Produkts nicht klar genug. Die Antworten waren zu allgemein und der Prospect blieb skeptisch. Discovery-Phase fehlte komplett.",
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
    {
        "rep_email": "anna@acme.de",
        "source": "manual_upload",
        "duration_seconds": 510,
        "call_date": "2026-05-12T08:45:00",
        "prospect_type": "SaaS / Mid-Market",
        "call_type": "cold_call",
        "status": "transcribing",
    },
    {
        "rep_email": "anna@acme.de",
        "source": "manual_upload",
        "duration_seconds": 930,
        "call_date": "2026-05-11T15:00:00",
        "prospect_type": "B2B / Enterprise",
        "call_type": "discovery",
        "status": "analyzing",
        "transcript_text": "User: Guten Tag, Anna Müller von Acme. Spreche ich mit Herrn Richter?\nProspect: Ja, hallo.\nRep: Herr Richter, wir helfen Enterprise-Vertriebsteams...",
    },
    # --- Ben Kraft ---
    {
        "rep_email": "ben@acme.de",
        "source": "manual_upload",
        "duration_seconds": 980,
        "call_date": "2026-05-10T13:30:00",
        "prospect_type": "Fintech",
        "call_type": "cold_call",
        "status": "done",
        "transcript_text": _TRANSCRIPT_BEN_1,
        "coaching": {
            "overall_score": 79,
            "summary": "Ben zeigte gute Produktkenntnisse, sprach aber in der Eröffnung zu schnell und ließ dem Prospect kaum Raum zum Verstehen. Der Einwand 'warum sollte ich das nicht selber machen' wurde nicht stark genug beantwortet.",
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
    {
        "rep_email": "ben@acme.de",
        "source": "manual_upload",
        "duration_seconds": 1500,
        "call_date": "2026-05-09T10:00:00",
        "prospect_type": "Retail",
        "call_type": "follow_up",
        "status": "done",
        "transcript_text": _TRANSCRIPT_BEN_2,
        "coaching": {
            "overall_score": 63,
            "summary": "Ben verbrachte zu viel Zeit mit Preis- und Feature-Details, ohne den echten Pain des Prospects zu verstehen. Das Gespräch zog sich unnötig in die Länge. Discovery kam zu spät und zu kurz.",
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
    {
        "rep_email": "ben@acme.de",
        "source": "manual_upload",
        "duration_seconds": 1185,
        "call_date": "2026-05-07T09:30:00",
        "prospect_type": "SaaS / Mid-Market",
        "call_type": "discovery",
        "status": "done",
        "transcript_text": _TRANSCRIPT_BEN_3,
        "coaching": {
            "overall_score": 88,
            "summary": "Starker Call. Ben nutzte einen Warm-Opener über den gemeinsamen Kontakt, stellte gezielt Discovery-Fragen und konnte direkt an einem aktuellen Pain anknüpfen. Demo wurde erfolgreich im Call gebucht.",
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
    {
        "rep_email": "ben@acme.de",
        "source": "manual_upload",
        "duration_seconds": 810,
        "call_date": "2026-05-05T16:00:00",
        "prospect_type": "Manufacturing",
        "call_type": "cold_call",
        "status": "done",
        "transcript_text": _TRANSCRIPT_BEN_4,
        "coaching": {
            "overall_score": 71,
            "summary": "Ben handhabte den kleinen Teamgröße-Einwand gut und entlockte einen klaren Pain. Der Abschluss war schwach – kein konkreter Next-Step-Termin vereinbart, nur 'nächste Woche'.",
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
    {
        "rep_email": "ben@acme.de",
        "source": "manual_upload",
        "duration_seconds": 720,
        "call_date": "2026-05-12T11:00:00",
        "prospect_type": "Fintech",
        "call_type": "cold_call",
        "status": "transcribing",
    },
    {
        "rep_email": "ben@acme.de",
        "source": "manual_upload",
        "duration_seconds": 660,
        "call_date": "2026-05-11T14:00:00",
        "prospect_type": "SaaS / SMB",
        "call_type": "cold_call",
        "status": "analyzing",
        "transcript_text": "User: Guten Tag, Ben Kraft von Acme Solutions. Spreche ich mit Frau Bergmann?\nProspect: Ja.\nRep: Frau Bergmann, ich rufe an wegen unserer Coaching-Plattform...",
    },
]


def seed(db: Session) -> None:
    # --- Workspace ---
    workspace = db.query(Workspace).filter(Workspace.slug == "demo").first()
    if workspace:
        print("  skip  workspace 'demo' (already exists)")
    else:
        # NUM-1520: demo workspaces reseed into the meeting shell; flip back
        # per-workspace with scripts/set_product_mode.py --mode sales.
        workspace = Workspace(
            id=uuid.uuid4(), name="Acme Demo", slug="demo", product_mode="meeting"
        )
        db.add(workspace)
        db.flush()
        print(f"  create workspace  {workspace.name}")
    db.commit()

    # --- Users ---
    rep_by_email: dict[str, User] = {}
    for user in SEED_USERS:
        existing = db.query(User).filter(User.email == user["email"]).first()
        if existing:
            print(f"  skip  {user['email']} (already exists)")
            rep_by_email[user["email"]] = existing
        else:
            rep = User(
                email=user["email"],
                name=user["name"],
                role=user["role"],
                password_hash=_hash(user["password"]),
            )
            db.add(rep)
            db.flush()
            rep_by_email[user["email"]] = rep
            print(f"  create {user['role']:8s}  {user['email']}")
    db.commit()

    # --- Workspace members ---
    for rep in rep_by_email.values():
        existing_member = (
            db.query(WorkspaceMember)
            .filter(
                WorkspaceMember.workspace_id == workspace.id,
                WorkspaceMember.user_id == rep.id,
            )
            .first()
        )
        if not existing_member:
            role = "manager" if rep.role == "manager" else "member"
            db.add(WorkspaceMember(workspace_id=workspace.id, user_id=rep.id, role=role))
            print(f"  create membership  {rep.email} -> {workspace.name} ({role})")
    db.commit()

    # --- Calls ---
    for call_data in SEED_CALLS:
        rep = rep_by_email[call_data["rep_email"]]

        # Skip if a call for this rep on this date already exists
        existing_call = (
            db.query(Call)
            .filter(
                Call.rep_id == rep.id,
                Call.call_date == _dt(call_data["call_date"]),
            )
            .first()
        )
        if existing_call:
            print(f"  skip  call {call_data['call_date']} for {call_data['rep_email']} (already exists)")
            continue

        call = Call(
            id=uuid.uuid4(),
            workspace_id=workspace.id,
            rep_id=rep.id,
            source=call_data["source"],
            duration_seconds=call_data.get("duration_seconds"),
            call_date=_dt(call_data["call_date"]),
            prospect_type=call_data.get("prospect_type"),
            call_type=call_data.get("call_type"),
            status=call_data["status"],
        )
        db.add(call)
        db.flush()

        # Transcript: create for done + analyzing calls
        if call_data.get("transcript_text") and call_data["status"] in ("done", "analyzing"):
            full_text = call_data["transcript_text"]
            transcript = Transcript(
                id=uuid.uuid4(),
                call_id=call.id,
                language="de",
                full_text=full_text,
                segments=_make_segments(full_text),
            )
            db.add(transcript)

        # CoachingResult: only for done calls
        if call_data["status"] == "done" and "coaching" in call_data:
            c = call_data["coaching"]
            result = CoachingResult(
                id=uuid.uuid4(),
                call_id=call.id,
                overall_score=c["overall_score"],
                summary=c["summary"],
                strengths=c["strengths"],
                improvements=c["improvements"],
                objection_handling_score=c["objection_handling_score"],
                discovery_score=c["discovery_score"],
                issue_tags=c["issue_tags"],
                raw_claude_response=None,
            )
            db.add(result)

        print(
            f"  create call  {call_data['status']:12s}  {call_data['rep_email']}  {call_data['call_date'][:10]}"
            + (f"  score={c['overall_score']}" if call_data["status"] == "done" and "coaching" in call_data else "")
        )

    db.commit()
    print("Seed complete.")


if __name__ == "__main__":
    with SessionLocal() as db:
        seed(db)
