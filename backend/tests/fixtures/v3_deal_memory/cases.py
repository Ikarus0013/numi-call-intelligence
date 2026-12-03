"""Multi-call synthetic deal fixture for the L6 deal-memory layer (NUM-857).

One German B2B deal ("Acme Logistik") across four calls, in the persisted
event-timeline form (coaching_results.event_timeline, version 2). The deal
plants every cross-call phenomenon the memory layer must detect, with a
machine-readable expectation manifest so tests (and the P6 eval gate,
which reuses this fixture) can assert exact firing:

Planted facts
-------------
- Budget contradiction: call 1 names 50.000 EUR, call 3 names 30.000 EUR.
- Timeline contradiction: calls 1+2 place the decision in Q3, call 4
  moves it to Q1 next year (the NUM-857 headline case). Calls 1->2 agree,
  so the chain detector must fire exactly once (call 2 vs call 4).
- Kept promise: rep promises the ROI-Berechnung in call 1; the prospect
  acknowledges receiving it in call 2.
- Unkept promise: rep promises DSGVO-Dokumentation in call 2; it never
  comes up again.
- Open promise: rep promises an adjusted offer in call 4 (no later call).
- What-changed: competitor Gong enters in call 2, CFO Brandt appears as
  blocker in call 3, the budget figure moves in call 3, the decision
  timeline moves in call 4, Frau Weber flips neutral -> champion in
  call 4 (a stance CHANGE, deliberately not a champion<->blocker
  contradiction, to pin that boundary).
- Repeated pain: the manual-reporting pain recurs verbatim-ish in call 3
  and must NOT register as a new pain point.

Stdlib-only on purpose: the evals harness imports fixtures without the
app's dependency stack.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = 1

_TIMELINE_VERSION = 2

# Buckets that exist in the version-2 taxonomy but are empty in a given
# call still appear as empty lists, mirroring the extractor's contract
# ("missing event type -> empty list, never fabricate").
_ALL_BUCKETS = (
    "questions",
    "objections",
    "claims",
    "buying_signals",
    "commitments",
    "pain_points",
    "stakeholder_mentions",
    "competitor_mentions",
    "pricing_mentions",
    "rep_promises",
    "timeline_statements",
    "budget_mentions",
    "discount_moments",
    "consent_moments",
    "sensitive_data_flags",
    "feature_requests",
    "risk_statements",
    "meta_statements",
)

_BUCKET_TO_TYPE = {b: b[:-1] for b in _ALL_BUCKETS}


def _build_timeline(buckets: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Replicates event_extraction.build_event_timeline for fixture data."""
    events_by_type = {b: list(buckets.get(b, [])) for b in _ALL_BUCKETS}
    flat: list[dict[str, Any]] = []
    for bucket, events in events_by_type.items():
        for ev in events:
            flat.append({"type": _BUCKET_TO_TYPE[bucket], **ev})
    flat.sort(key=lambda e: float(e.get("timestamp_seconds") or 0.0))
    return {
        "version": _TIMELINE_VERSION,
        "events_by_type": events_by_type,
        "flat": flat,
    }


@dataclass(frozen=True)
class SyntheticDealCall:
    call_id: str
    call_index: int
    call_date: str  # YYYY-MM-DD
    call_type: str
    title: str
    timeline: dict[str, Any]


@dataclass(frozen=True)
class ExpectedContradiction:
    kind: str
    earlier_call_index: int
    later_call_index: int
    earlier_quote_substring: str
    later_quote_substring: str


@dataclass(frozen=True)
class ExpectedPromise:
    promise_call_index: int
    quote_substring: str
    status: str  # addressed | not_addressed | open
    evidence_call_index: int | None = None


@dataclass(frozen=True)
class ExpectedChange:
    to_call_index: int
    change_type: str
    quote_substring: str


@dataclass(frozen=True)
class SyntheticDeal:
    deal_id: str
    deal_name: str
    calls: tuple[SyntheticDealCall, ...]
    expected_contradictions: tuple[ExpectedContradiction, ...]
    expected_promises: tuple[ExpectedPromise, ...]
    expected_changes: tuple[ExpectedChange, ...] = field(default=())
    # Phenomena that must NOT fire — pins detector boundaries.
    forbidden_change_types_by_call: dict[int, tuple[str, ...]] = field(
        default_factory=dict
    )


def _ev(event_id: str, ts: float, quote: str, speaker: str, **fields: Any) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "timestamp_seconds": ts,
        "verbatim_quote": quote,
        "speaker": speaker,
        **fields,
    }


_CALL_1 = SyntheticDealCall(
    call_id="dm-call-1",
    call_index=1,
    call_date="2026-04-14",
    call_type="discovery",
    title="Discovery: Pain, Budget 50k, Entscheidung Q3",
    timeline=_build_timeline({
        "pain_points": [
            _ev(
                "pp_001", 210.0,
                "Wir verlieren jede Woche fast zwei Tage mit manuellem Reporting.",
                "prospect",
                prospect_verbatim="Wir verlieren jede Woche fast zwei Tage mit manuellem Reporting.",
                urgency_language="implicit",
                quantified=True,
            ),
        ],
        "budget_mentions": [
            _ev(
                "bud_001", 540.0,
                "Wir haben dafür rund 50.000 Euro pro Jahr eingeplant.",
                "prospect",
                has_concrete_number=True,
                number_kind="currency_amount",
            ),
        ],
        "timeline_statements": [
            _ev(
                "tl_001", 600.0,
                "Die Entscheidung soll im Q3 fallen.",
                "prospect",
                refers_to="decision",
                specificity="relative_period",
            ),
        ],
        "stakeholder_mentions": [
            _ev(
                "sh_001", 660.0,
                "Da muss auch Frau Weber, unsere IT-Leiterin, mit draufschauen.",
                "prospect",
                name_or_role="Frau Weber",
                stance="neutral",
            ),
        ],
        "rep_promises": [
            _ev(
                "prom_001", 900.0,
                "Ich schicke Ihnen bis Freitag unsere ROI-Berechnung für Ihr Team zu.",
                "rep",
                promise_type="send_materials",
                has_deadline=True,
            ),
        ],
        "commitments": [
            _ev(
                "com_001", 960.0,
                "Lassen Sie uns nächste Woche einen Demo-Termin machen.",
                "rep",
                strength=0.7,
                has_date=False,
                has_owner=True,
                mutual=True,
            ),
        ],
    }),
)

_CALL_2 = SyntheticDealCall(
    call_id="dm-call-2",
    call_index=2,
    call_date="2026-04-21",
    call_type="demo",
    title="Demo: ROI-Berechnung angekommen, Gong taucht auf, DSGVO-Zusage",
    timeline=_build_timeline({
        "meta_statements": [
            _ev(
                "meta_001", 30.0,
                "Danke für die ROI-Berechnung, die Sie uns geschickt haben.",
                "prospect",
                meta_type="other",
            ),
        ],
        "timeline_statements": [
            _ev(
                "tl_001", 480.0,
                "Wir wollen die Entscheidung weiterhin im Q3 treffen.",
                "prospect",
                refers_to="decision",
                specificity="relative_period",
            ),
        ],
        "competitor_mentions": [
            _ev(
                "comp_001", 720.0,
                "Wir schauen uns parallel auch Gong an.",
                "prospect",
                name="Gong",
                context="evaluating",
            ),
        ],
        "pricing_mentions": [
            _ev(
                "pr_001", 1100.0,
                "Die Professional-Stufe liegt bei 4.000 Euro im Monat.",
                "rep",
                who_initiated="prospect",
                anchored_to_value=False,
            ),
        ],
        "rep_promises": [
            _ev(
                "prom_002", 1300.0,
                "Ich kläre die DSGVO-Dokumentation mit unserem Datenschutzbeauftragten und melde mich dazu.",
                "rep",
                promise_type="internal_check",
                has_deadline=False,
            ),
        ],
    }),
)

_CALL_3 = SyntheticDealCall(
    call_id="dm-call-3",
    call_index=3,
    call_date="2026-05-05",
    call_type="follow_up",
    title="Follow-up: CFO Brandt blockt, Budget rutscht auf 30k",
    timeline=_build_timeline({
        "stakeholder_mentions": [
            _ev(
                "sh_001", 120.0,
                "Unser CFO, Herr Brandt, sieht die Ausgabe kritisch.",
                "prospect",
                name_or_role="Herr Brandt",
                stance="blocker",
            ),
        ],
        "budget_mentions": [
            _ev(
                "bud_001", 300.0,
                "Wir können eher 30.000 Euro freigeben.",
                "prospect",
                has_concrete_number=True,
                number_kind="currency_amount",
            ),
        ],
        "objections": [
            _ev(
                "obj_001", 360.0,
                "30.000 Euro sind immer noch viel Geld für uns.",
                "prospect",
                objection_type="price",
                acknowledged_by_rep=True,
                addressed=True,
                resolved=False,
            ),
        ],
        "pain_points": [
            _ev(
                "pp_001", 500.0,
                "Das manuelle Reporting kostet uns weiterhin fast zwei Tage pro Woche.",
                "prospect",
                prospect_verbatim="Das manuelle Reporting kostet uns weiterhin fast zwei Tage pro Woche.",
                urgency_language="implicit",
                quantified=True,
            ),
        ],
        "commitments": [
            _ev(
                "com_001", 800.0,
                "Ich bespreche das intern mit Herrn Brandt und wir melden uns Ende der Woche.",
                "prospect",
                strength=0.5,
                has_date=True,
                has_owner=True,
                mutual=False,
            ),
        ],
    }),
)

_CALL_4 = SyntheticDealCall(
    call_id="dm-call-4",
    call_index=4,
    call_date="2026-05-26",
    call_type="closing",
    title="Verhandlung: Entscheidung rutscht auf Q1 nächsten Jahres, Weber wird Champion",
    timeline=_build_timeline({
        "timeline_statements": [
            _ev(
                "tl_001", 240.0,
                "Die Entscheidung fällt jetzt erst im Q1 nächsten Jahres.",
                "prospect",
                refers_to="decision",
                specificity="relative_period",
            ),
        ],
        "stakeholder_mentions": [
            _ev(
                "sh_001", 420.0,
                "Frau Weber unterstützt das Projekt inzwischen voll und ganz.",
                "prospect",
                name_or_role="Frau Weber",
                stance="champion",
            ),
        ],
        "rep_promises": [
            _ev(
                "prom_003", 900.0,
                "Ich stelle Ihnen bis Mittwoch ein angepasstes Angebot für den reduzierten Umfang zusammen.",
                "rep",
                promise_type="pricing_info",
                has_deadline=True,
            ),
        ],
    }),
)


DEAL_MEMORY_FIXTURE = SyntheticDeal(
    deal_id="dm-deal-acme-logistik",
    deal_name="Acme Logistik GmbH",
    calls=(_CALL_1, _CALL_2, _CALL_3, _CALL_4),
    expected_contradictions=(
        ExpectedContradiction(
            kind="budget_conflict",
            earlier_call_index=1,
            later_call_index=3,
            earlier_quote_substring="50.000 Euro",
            later_quote_substring="30.000 Euro",
        ),
        ExpectedContradiction(
            kind="timeline_conflict",
            earlier_call_index=2,
            later_call_index=4,
            earlier_quote_substring="im Q3",
            later_quote_substring="Q1 nächsten Jahres",
        ),
    ),
    expected_promises=(
        ExpectedPromise(
            promise_call_index=1,
            quote_substring="ROI-Berechnung",
            status="addressed",
            evidence_call_index=2,
        ),
        ExpectedPromise(
            promise_call_index=2,
            quote_substring="DSGVO-Dokumentation",
            status="not_addressed",
        ),
        ExpectedPromise(
            promise_call_index=4,
            quote_substring="angepasstes Angebot",
            status="open",
        ),
    ),
    expected_changes=(
        ExpectedChange(2, "new_competitor", "Gong"),
        ExpectedChange(2, "rep_promise_made", "DSGVO-Dokumentation"),
        ExpectedChange(3, "new_stakeholder", "Herr Brandt"),
        ExpectedChange(3, "budget_value_changed", "30.000 Euro"),
        ExpectedChange(3, "new_commitment", "bespreche das intern"),
        ExpectedChange(4, "timeline_changed", "Q1 nächsten Jahres"),
        ExpectedChange(4, "stakeholder_stance_changed", "unterstützt das Projekt"),
        ExpectedChange(4, "rep_promise_made", "angepasstes Angebot"),
    ),
    forbidden_change_types_by_call={
        # The repeated reporting pain in call 3 must not read as new.
        3: ("new_pain_point",),
        # Calls 1+2 agree on Q3 — no timeline change between them.
        2: ("timeline_changed",),
    },
)
