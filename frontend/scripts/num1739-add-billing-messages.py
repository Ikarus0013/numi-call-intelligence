#!/usr/bin/env python3
"""One-shot: add settings.billing copy to messages/{en,de,nl}.json (NUM-1739).

Written as a script rather than three hand edits so the three locales
cannot drift in key set — it asserts parity before writing. Keeping it in
the tree makes the next copy change reproducible.

German uses real umlauts (aeoeue transliteration is never acceptable in
shipped copy) and no em-dashes, per house style.
"""

from __future__ import annotations

import json
import pathlib
import sys

MESSAGES = pathlib.Path(__file__).resolve().parent.parent / "messages"

BILLING = {
    "en": {
        "navLabel": "Billing",
        "heading": "Billing",
        "subheading": "Your subscription, payment method and invoices.",
        "statusLabel": "Status",
        "statusNone": "No subscription",
        "statusTrialing": "Free trial",
        "statusActive": "Active",
        "statusPastDue": "Payment failed",
        "statusPaused": "Paused",
        "statusCanceled": "Ended",
        "priceLabel": "Price",
        "pricePerSeat": "{price} per user per month",
        "seatsLabel": "Users",
        "trialEndsLabel": "Trial ends",
        "trialEndsIn": "{days} days left",
        "nextBilledLabel": "Next charge",
        "cancelScheduledLabel": "Access ends",
        "cancelScheduledNote": "Your subscription is set to end. You keep access until then.",
        "manageButton": "Manage payment method and invoices",
        "manageHint": "Opens Paddle, our payment provider and merchant of record.",
        "cancelButton": "Cancel subscription",
        "cancelConfirm": "Cancel this subscription? Access ends at the end of the period you have paid for.",
        "cancelConfirmTrial": "Cancel this trial? Access ends immediately and you will not be charged.",
        "cancelPending": "Cancelling...",
        "canceledSuccess": "Your subscription has been cancelled.",
        "startTrialButton": "Start free trial",
        "notConfigured": "Billing is not set up on this environment.",
        "notEnforced": "Billing is currently not enforced on this environment.",
        "managerOnly": "Only a workspace manager can change billing.",
        "loadError": "We could not load your billing details. Reload the page to try again.",
        "actionError": "That did not work. Try again, or contact support if it keeps failing.",
    },
    "de": {
        "navLabel": "Abrechnung",
        "heading": "Abrechnung",
        "subheading": "Ihr Abonnement, Ihre Zahlungsmethode und Ihre Rechnungen.",
        "statusLabel": "Status",
        "statusNone": "Kein Abonnement",
        "statusTrialing": "Kostenlose Testphase",
        "statusActive": "Aktiv",
        "statusPastDue": "Zahlung fehlgeschlagen",
        "statusPaused": "Pausiert",
        "statusCanceled": "Beendet",
        "priceLabel": "Preis",
        "pricePerSeat": "{price} pro Nutzer und Monat",
        "seatsLabel": "Nutzer",
        "trialEndsLabel": "Testphase endet",
        "trialEndsIn": "noch {days} Tage",
        "nextBilledLabel": "Nächste Abbuchung",
        "cancelScheduledLabel": "Zugang endet",
        "cancelScheduledNote": "Ihr Abonnement läuft aus. Bis dahin behalten Sie den Zugang.",
        "manageButton": "Zahlungsmethode und Rechnungen verwalten",
        "manageHint": "Öffnet Paddle, unseren Zahlungsdienstleister und Verkäufer.",
        "cancelButton": "Abonnement kündigen",
        "cancelConfirm": "Dieses Abonnement kündigen? Der Zugang endet am Ende des bereits bezahlten Zeitraums.",
        "cancelConfirmTrial": "Diese Testphase beenden? Der Zugang endet sofort und es wird nichts berechnet.",
        "cancelPending": "Wird gekündigt...",
        "canceledSuccess": "Ihr Abonnement wurde gekündigt.",
        "startTrialButton": "Kostenlose Testphase starten",
        "notConfigured": "Die Abrechnung ist in dieser Umgebung nicht eingerichtet.",
        "notEnforced": "Die Abrechnung ist in dieser Umgebung derzeit nicht aktiv.",
        "managerOnly": "Nur Managerinnen und Manager des Workspace können die Abrechnung ändern.",
        "loadError": "Wir konnten Ihre Abrechnungsdaten nicht laden. Laden Sie die Seite neu.",
        "actionError": "Das hat nicht funktioniert. Versuchen Sie es erneut oder wenden Sie sich an den Support.",
    },
    "nl": {
        "navLabel": "Facturatie",
        "heading": "Facturatie",
        "subheading": "Je abonnement, betaalmethode en facturen.",
        "statusLabel": "Status",
        "statusNone": "Geen abonnement",
        "statusTrialing": "Gratis proefperiode",
        "statusActive": "Actief",
        "statusPastDue": "Betaling mislukt",
        "statusPaused": "Gepauzeerd",
        "statusCanceled": "Beëindigd",
        "priceLabel": "Prijs",
        "pricePerSeat": "{price} per gebruiker per maand",
        "seatsLabel": "Gebruikers",
        "trialEndsLabel": "Proefperiode eindigt",
        "trialEndsIn": "nog {days} dagen",
        "nextBilledLabel": "Volgende afschrijving",
        "cancelScheduledLabel": "Toegang eindigt",
        "cancelScheduledNote": "Je abonnement loopt af. Tot die datum behoud je toegang.",
        "manageButton": "Betaalmethode en facturen beheren",
        "manageHint": "Opent Paddle, onze betaalprovider en verkoper.",
        "cancelButton": "Abonnement opzeggen",
        "cancelConfirm": "Dit abonnement opzeggen? De toegang eindigt aan het einde van de periode die je hebt betaald.",
        "cancelConfirmTrial": "Deze proefperiode stoppen? De toegang eindigt direct en er wordt niets afgeschreven.",
        "cancelPending": "Bezig met opzeggen...",
        "canceledSuccess": "Je abonnement is opgezegd.",
        "startTrialButton": "Gratis proefperiode starten",
        "notConfigured": "Facturatie is niet ingesteld in deze omgeving.",
        "notEnforced": "Facturatie is momenteel niet actief in deze omgeving.",
        "managerOnly": "Alleen een manager van de workspace kan de facturatie wijzigen.",
        "loadError": "We konden je facturatiegegevens niet laden. Vernieuw de pagina.",
        "actionError": "Dat werkte niet. Probeer het opnieuw of neem contact op met support.",
    },
}


def main() -> int:
    key_sets = {loc: set(v) for loc, v in BILLING.items()}
    if len({frozenset(s) for s in key_sets.values()}) != 1:
        print("locale key sets diverge:", file=sys.stderr)
        base = key_sets["en"]
        for loc, keys in key_sets.items():
            if keys != base:
                print(f"  {loc}: +{keys - base} -{base - keys}", file=sys.stderr)
        return 1

    for loc, block in BILLING.items():
        path = MESSAGES / f"{loc}.json"
        data = json.loads(path.read_text())
        settings = data.setdefault("settings", {})
        settings["billing"] = block
        # nav.billing drives the left-rail label.
        settings.setdefault("nav", {})["billing"] = block["navLabel"]
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        print(f"{loc}: settings.billing + settings.nav.billing written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
