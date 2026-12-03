"""app/legal/avv.py — vendored AVV / DPA body (NUM-412).

The body is held as two language sections (DE + EN). Both ship in the same
PDF and both are rendered to the onboarding step so the customer can read
either before clicking "I agree on behalf of my organization".

Bumping ``AVV_VERSION`` is the supported way to roll out a revised AVV:
the workspace is then considered to have no current signature and the
wizard will re-prompt. Prior signatures on the ledger remain immutable.

Entity placeholders in the source draft (``[ANBIETER]``, ``[ADRESSE]``,
``[PROVIDER]``) are filled in at module import time from
:class:`app.legal.avv.AVVProvider` so the running entity name lives in
exactly one place. The pre-registration default is the same name used
on landing/legal/dpa.html (Einzelunternehmer trading as Numi).
"""

from __future__ import annotations

from dataclasses import dataclass

AVV_VERSION = "avv.v1.2026-06-01"

# Per memory feedback `feedback_legal_doc_entity_name.md`: signing entity
# defaults to Ron Junior van Cann (Einzelunternehmer trading as Numi) until
# the operating entity is registered. Match landing/legal/dpa.html copy.
PROVIDER_NAME = "Ron Junior van Cann, Einzelunternehmer (trading as Numi)"
PROVIDER_ADDRESS = "Germany — contact: privacy@numigtm.com"


@dataclass(frozen=True)
class AVVDocument:
    version: str
    provider_name: str
    provider_address: str
    body_de: str
    body_en: str


_BODY_DE = """\
# Auftragsverarbeitungsvereinbarung (AVV)

> **DRAFT — policies in active review, lawyer review mandatory before first paying customer.**

### Präambel

Diese Auftragsverarbeitungsvereinbarung ("AVV") konkretisiert die datenschutzrechtlichen Pflichten der Parteien aus dem zwischen ihnen abgeschlossenen Hauptvertrag über die Nutzung des Dienstes "Numi" ("Hauptvertrag"). Sie folgt der Standardvertragsklausel der EU-Kommission gem. Art. 28 Abs. 7 DSGVO (Durchführungsbeschluss (EU) 2021/915).

### Parteien

**Verantwortlicher:** der im Hauptvertrag genannte Kunde ("Verantwortlicher").
**Auftragsverarbeiter:** {provider_name}, {provider_address} ("Auftragsverarbeiter").

### 1. Gegenstand, Art und Zweck der Verarbeitung

1.1 Gegenstand der Verarbeitung ist die Bereitstellung des Dienstes Numi an den Verantwortlichen gemäß Hauptvertrag.

1.2 Art und Zweck: Aufzeichnung, Transkription, KI-gestützte Auswertung von Sales-Calls, Aggregation auf Team-Ebene, Speicherung, Bereitstellung in der Weboberfläche, Übergabe an vom Verantwortlichen konfigurierte Drittsysteme (z. B. CRM).

1.3 Dauer: Laufzeit des Hauptvertrags zzgl. der in Ziffer 9 geregelten Lösch-/Rückgabefristen.

### 2. Kategorien betroffener Personen und Daten

2.1 Betroffene Personen: (a) Mitarbeitende des Verantwortlichen (insb. Vertriebsmitarbeitende, Manager), (b) Gesprächspartner des Verantwortlichen (insb. Interessenten, Kunden), (c) sonstige Personen, deren Stimme/Daten in Aufnahmen vorkommen.

2.2 Datenkategorien: Stamm- und Kontaktdaten (Name, geschäftliche E-Mail, Rolle, Telefon); Audioaufnahmen von Verkaufsgesprächen; Transkripte und KI-generierte Inhaltsanalysen; Metadaten (Zeitstempel, Dauer, Teilnehmer, CRM-Verknüpfungen); Nutzungs- und Telemetriedaten zur Servicenutzung.

2.3 Besondere Kategorien personenbezogener Daten (Art. 9 DSGVO) sind nicht Verarbeitungsgegenstand. Der Verantwortliche stellt sicher, dass solche Daten nicht unbeabsichtigt eingespielt werden.

### 3. Pflichten des Auftragsverarbeiters

3.1 Der Auftragsverarbeiter verarbeitet personenbezogene Daten ausschließlich auf dokumentierte Weisung des Verantwortlichen. Der Hauptvertrag, diese AVV sowie die Konfiguration des Dienstes durch den Verantwortlichen gelten als solche Weisungen.

3.2 Der Auftragsverarbeiter informiert den Verantwortlichen unverzüglich, wenn er der Auffassung ist, dass eine Weisung gegen geltendes Datenschutzrecht verstößt.

3.3 Der Auftragsverarbeiter verpflichtet zur Vertraulichkeit gem. Art. 28 Abs. 3 lit. b und Art. 29 DSGVO alle zur Verarbeitung befugten Personen.

3.4 Der Auftragsverarbeiter unterstützt den Verantwortlichen bei der Erfüllung seiner Pflichten nach Art. 32 bis 36 DSGVO sowie bei der Erfüllung der Rechte betroffener Personen (Art. 12 ff. DSGVO).

3.5 Der Auftragsverarbeiter meldet dem Verantwortlichen Datenschutzverletzungen ohne unangemessene Verzögerung, in der Regel innerhalb von 48 Stunden nach Kenntniserlangung.

3.6 Der Auftragsverarbeiter stellt dem Verantwortlichen die erforderlichen Informationen zum Nachweis der Einhaltung der in Art. 28 DSGVO niedergelegten Pflichten zur Verfügung.

### 4. Technische und organisatorische Maßnahmen (TOMs)

Der Auftragsverarbeiter trifft die in Anlage 1 beschriebenen TOMs (Art. 32 DSGVO). Wesentliche Änderungen werden dokumentiert. Die jeweils aktuelle Fassung wird auf Anfrage bereitgestellt.

### 5. Unterauftragsverarbeiter

5.1 Der Verantwortliche erteilt dem Auftragsverarbeiter eine allgemeine Genehmigung zur Beauftragung von Unterauftragsverarbeitern. Eine Liste der aktuell eingesetzten Unterauftragsverarbeiter findet sich in Anlage 2 sowie unter https://www.numigtm.com/legal/subprocessors.

5.2 Der Auftragsverarbeiter informiert den Verantwortlichen mindestens 30 Tage vor dem Hinzufügen oder Austausch eines Unterauftragsverarbeiters. Der Verantwortliche kann der Änderung aus berechtigten datenschutzrechtlichen Gründen innerhalb dieser Frist widersprechen.

5.3 Mit jedem Unterauftragsverarbeiter schließt der Auftragsverarbeiter Verträge, die im Wesentlichen die in dieser AVV niedergelegten Pflichten widerspiegeln.

### 6. Drittlandübermittlungen

Übermittlungen in Drittländer erfolgen nur, wenn ein Angemessenheitsbeschluss vorliegt oder geeignete Garantien gem. Art. 46 DSGVO (insbesondere die EU-Standardvertragsklauseln 2021/914) abgeschlossen sind und ggf. zusätzliche Maßnahmen umgesetzt werden.

### 7. Rechte betroffener Personen

Der Auftragsverarbeiter unterstützt den Verantwortlichen mit geeigneten technischen und organisatorischen Maßnahmen bei der Beantwortung von Anfragen betroffener Personen. Anfragen, die direkt an den Auftragsverarbeiter gerichtet werden, leitet dieser unverzüglich an den Verantwortlichen weiter.

### 8. Audit-Rechte

8.1 Der Verantwortliche hat das Recht, die Einhaltung dieser AVV durch den Auftragsverarbeiter zu prüfen.

8.2 Soweit möglich, erfolgt der Nachweis vorrangig durch Vorlage aktueller Zertifikate, Testate (z. B. ISO 27001, SOC 2) oder Auditberichte. Vor-Ort-Prüfungen werden mit angemessener Vorankündigung (i. d. R. 30 Tage), während üblicher Geschäftszeiten und ohne wesentliche Betriebsstörung durchgeführt; Kosten trägt der Verantwortliche, sofern nicht ein wesentlicher Verstoß festgestellt wird.

### 9. Beendigung, Rückgabe und Löschung

Nach Beendigung des Hauptvertrags löscht der Auftragsverarbeiter alle in seinem Auftrag verarbeiteten personenbezogenen Daten innerhalb von 30 Tagen oder gibt sie auf Wunsch des Verantwortlichen zurück, sofern keine gesetzlichen Aufbewahrungspflichten entgegenstehen. Backups werden im Rahmen der regulären Backup-Rotation gelöscht.

### 10. Haftung

Es gelten die Haftungsregelungen des Hauptvertrags. Art. 82 DSGVO bleibt unberührt.

### 11. Schlussbestimmungen

11.1 Im Konfliktfall geht diese AVV dem Hauptvertrag in datenschutzrechtlichen Fragen vor.

11.2 Es gilt das Recht der Bundesrepublik Deutschland.

11.3 Sollten einzelne Bestimmungen unwirksam sein, bleibt die Wirksamkeit der übrigen Bestimmungen unberührt.

### Anlage 1 — Technische und organisatorische Maßnahmen (Zusammenfassung)

- Vertraulichkeit: rollenbasierte Zugriffskontrollen, MFA für administrative Zugänge, Need-to-know-Prinzip, getrennte Umgebungen (Dev/Staging/Prod), Verschlüsselung in Transit (TLS 1.2+) und at Rest (AES-256).
- Integrität: Audit-Logs, Versionierung, Code-Reviews, Vier-Augen-Prinzip für Produktivänderungen.
- Verfügbarkeit: redundante EU-Hosting-Regionen, tägliche Backups, dokumentiertes Backup-Restore-Verfahren.
- Belastbarkeit: Capacity-Monitoring, Auto-Scaling, Incident-Response-Prozess mit On-Call.
- Wiederherstellbarkeit: definierte RTO/RPO-Ziele (Ziel: RTO 24 h, RPO 24 h, wird vor erstem zahlenden Kunden verbindlich festgeschrieben).
- Verfahren zur regelmäßigen Überprüfung: mind. jährliche Überprüfung der TOMs, Vulnerability-Scans, externer Pentest vor erstem zahlenden Kunden geplant.
- Mitarbeitende: Verpflichtung auf Vertraulichkeit, Datenschutzschulung bei Onboarding.

### Anlage 2 — Unterauftragsverarbeiter (Stand 2026-06-01, indikativ)

Die aktuelle Liste wird unter https://www.numigtm.com/legal/subprocessors geführt. Wesentliche Änderungen werden 30 Tage vor Wirksamkeit angekündigt.
"""

_BODY_EN = """\
# Data Processing Agreement (DPA / AVV)

> **DRAFT — policies in active review, lawyer review mandatory before first paying customer.**

### Preamble

This Data Processing Agreement ("DPA") sets out the parties' obligations under data-protection law for the Processor's processing of personal data on behalf of the Controller under the main service agreement for "Numi" (the "Main Agreement"). It follows the standard contractual clauses of the European Commission under Art. 28 (7) GDPR (Commission Implementing Decision (EU) 2021/915).

### Parties

**Controller:** the Customer identified in the Main Agreement.
**Processor:** {provider_name}, {provider_address}.

### 1. Subject Matter, Nature and Purpose

1.1 Subject matter: provision of the Numi service under the Main Agreement.

1.2 Nature and purpose: recording, transcription, AI-assisted analysis of sales calls, team-level aggregation, storage, presentation in the web UI, hand-off to third-party systems configured by the Controller (e.g. CRM).

1.3 Duration: term of the Main Agreement plus the deletion/return periods set out in Section 9.

### 2. Categories of Data Subjects and Data

2.1 Data subjects: Controller's staff (in particular sales reps and managers); Controller's prospects and customers; other individuals whose voice/data appears in recordings.

2.2 Categories of data: contact data; audio recordings; transcripts and AI analyses; metadata (timestamps, duration, participants, CRM links); usage and telemetry.

2.3 Special categories under Art. 9 GDPR are not the intended subject of processing; the Controller ensures such data is not inadvertently introduced.

### 3. Processor Obligations

3.1 Processing is carried out only on the Controller's documented instructions. The Main Agreement, this DPA and the Controller's configuration of the Service constitute such instructions.

3.2 The Processor informs the Controller without undue delay if it considers an instruction to infringe applicable data-protection law.

3.3 Persons authorised to process personal data are bound to confidentiality under Art. 28 (3)(b) and Art. 29 GDPR.

3.4 The Processor assists the Controller with Art. 32–36 GDPR obligations and with data-subject requests under Art. 12 et seq. GDPR.

3.5 The Processor notifies the Controller of personal-data breaches without undue delay, typically within 48 hours of becoming aware.

3.6 The Processor makes available the information necessary to demonstrate compliance with Art. 28 GDPR.

### 4. Technical and Organisational Measures

The Processor implements the measures described in Annex 1. Material changes are documented; the current version is provided on request.

### 5. Sub-processors

5.1 The Controller grants general authorisation for the engagement of sub-processors. A current list is maintained at https://www.numigtm.com/legal/subprocessors and summarised in Annex 2.

5.2 The Processor informs the Controller at least 30 days in advance of any addition or replacement of a sub-processor. The Controller may object on reasonable data-protection grounds within that period.

5.3 The Processor concludes contracts with each sub-processor that substantially reflect the obligations under this DPA.

### 6. International Transfers

Transfers to third countries occur only where an adequacy decision applies or appropriate safeguards under Art. 46 GDPR (in particular the EU SCCs 2021/914) are in place, with additional measures where necessary.

### 7. Data Subject Rights

The Processor supports the Controller with appropriate measures in responding to data-subject requests. Requests received directly are forwarded to the Controller without undue delay.

### 8. Audit Rights

8.1 The Controller has the right to verify compliance with this DPA.

8.2 Where possible, compliance is demonstrated through current certifications (e.g. ISO 27001, SOC 2) or audit reports. On-site audits are conducted with reasonable notice (typically 30 days), during business hours and without material operational disruption; costs are borne by the Controller unless a material breach is established.

### 9. Termination, Return and Deletion

On termination of the Main Agreement, the Processor deletes all personal data processed on the Controller's behalf within 30 days, or returns it on the Controller's request, unless statutory retention obligations prevent it. Backups are deleted as part of regular backup rotation.

### 10. Liability

The liability provisions of the Main Agreement apply. Art. 82 GDPR remains unaffected.

### 11. Final Provisions

11.1 In case of conflict, this DPA prevails over the Main Agreement on data-protection matters.

11.2 German law applies.

11.3 Severability: invalidity of individual provisions does not affect the remaining provisions.

### Annex 1 — Technical and Organisational Measures (summary)

- Confidentiality: role-based access control, MFA on admin access, need-to-know, environment separation (dev/staging/prod), TLS 1.2+ in transit, AES-256 at rest.
- Integrity: audit logs, versioning, code review, four-eyes principle for production changes.
- Availability: redundant EU hosting regions, daily backups, documented restore procedure.
- Resilience: capacity monitoring, auto-scaling, on-call incident response.
- Recoverability: defined RTO/RPO targets (target RTO 24h, RPO 24h, to be finalised before first paying customer).
- Regular review: at least annual review of measures, vulnerability scanning, external pen-test planned before first paying customer.
- Personnel: confidentiality undertakings, data-protection training at onboarding.

### Annex 2 — Sub-processors (indicative, as of 2026-06-01)

Current list is maintained at https://www.numigtm.com/legal/subprocessors. Material changes are announced 30 days before they take effect.
"""


AVV_DOCUMENT = AVVDocument(
    version=AVV_VERSION,
    provider_name=PROVIDER_NAME,
    provider_address=PROVIDER_ADDRESS,
    body_de=_BODY_DE.format(
        provider_name=PROVIDER_NAME, provider_address=PROVIDER_ADDRESS
    ),
    body_en=_BODY_EN.format(
        provider_name=PROVIDER_NAME, provider_address=PROVIDER_ADDRESS
    ),
)


def get_avv(locale: str) -> tuple[str, str]:
    """Return ``(body, normalised_locale)`` for ``de`` or ``en`` (default ``de``)."""
    norm = "en" if locale.lower().startswith("en") else "de"
    body = AVV_DOCUMENT.body_en if norm == "en" else AVV_DOCUMENT.body_de
    return body, norm
