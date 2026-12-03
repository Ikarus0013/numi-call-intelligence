"""Synthesis layer: ONE coaching point per call (NUM-854, L5/C7).

The engine ranks everything it could say and says the one thing that
matters most. Pure functions only — no I/O, no LLM, no session. Same
inputs → byte-identical output; the planted-flaw register test replays
this module over committed tribunal records to prove the flaw IS the
coaching point on every fixture.

Candidate sources (all deterministic, all citation-backed):

1. derived_findings   — Phase 1.5 detections (missed_objection, …).
2. failed rubric items — tribunal items whose final assessment is
   no/partial; the rubric line is the anchor, the rater/critic rationale
   the evidence summary.
3. timeline signals   — patterns the rubric and the detections both
   miss but the grounded event stream proves: an unconditioned price
   drop (discount cave), a vague or missing next step.

Ranking: severity first (critical > high > medium), then source tier —
detection-layer findings (derived detections + timeline signals) beat
failed rubric items of the same severity, because they cite a concrete
deal-deciding moment while rubric misses grade technique — then
leverage (rubric weight for items, fixed per-type weights for
detections), then earliest timestamp, then key. A total order, so the
ONE priority point is deterministic. Everything else lands in
`ranked_findings` below it.

Should-have-said replay: the actual moment is quoted from the timeline
(evidence); the suggested line is what a strong rep says there, typed
`model_suggestion` with `is_evidence: false` so the UI can never present
it as a transcript quote.

Baselines (BetrVG-aware): rep vs own best call and rep vs team median —
deltas only, computed from aggregate score lists. No per-rep ranking,
no leaderboard surface, by design; works-council compliance is a schema
property here, not a UI convention.
"""

from __future__ import annotations

import re
import statistics
from typing import Any

from app.services.coaching_v2.calibration import MAX_PRAISE_ITEMS
from app.services.coaching_v2.rubrics import item_by_id

SYNTHESIS_VERSION = 1

_SEVERITY_RANK = {"critical": 3, "high": 2, "medium": 1}

# Within the detection layer: how deal-deciding the moment is. The
# next-step signals sit above the objection-limbo signal (a call without
# a real next step is dead regardless of the objection), whole-call
# absences (no number) rank last — they are real but generic.
_DETECTION_LEVERAGE = {
    "missed_objection": 3.0,
    "unconditioned_discount": 2.5,
    "no_next_step": 2.4,
    "vague_next_step": 2.4,
    "unresolved_objection_at_end": 2.2,
    "price_before_value": 1.8,
    "pain_not_quantified": 1.6,
    "no_number_named": 1.2,
}

# A derived detection and a rubric item can describe the same flaw; the
# merged candidate keeps the detection's event citation and borrows the
# rubric line as its anchor. The aliased rubric candidates are dropped
# rather than listed twice.
_DETECTION_RUBRIC_ALIAS: dict[str, tuple[str, ...]] = {
    "missed_objection": ("objection_acknowledged_before_answered",),
    "unresolved_objection_at_end": ("objection_acknowledged_before_answered",),
    "no_next_step": ("clear_next_step_proposed", "booked_specific_next_meeting"),
    "vague_next_step": ("clear_next_step_proposed", "booked_specific_next_meeting"),
}

# A rep commitment at or below this extractor-scored strength is not a
# real next step ("Ich melde mich nächste Woche per E-Mail" scores ~0.2;
# a dated calendar invite scores ~0.9).
_VAGUE_COMMITMENT_MAX_STRENGTH = 0.3

# Condition markers: a rep price move containing one of these traded the
# discount for something — that is negotiation, not a cave.
_CONDITION_MARKERS = (
    "wenn", "sofern", "falls", "im gegenzug", "bedingung",
    "vorausgesetzt", "dafür",
)

# Euro-adjacent number, German notation ("1.200 Euro", "499€").
_PRICE_RE = re.compile(
    r"(\d{1,3}(?:\.\d{3})*(?:,\d+)?)\s*(?:euro|eur|€)", re.IGNORECASE
)

# Static anchors for candidates with no rubric line to borrow.
_DETECTION_ANCHOR = {
    "missed_objection": (
        "Objections must be acknowledged before they are answered — and "
        "never ignored."
    ),
    "unresolved_objection_at_end": (
        "An acknowledged objection must be resolved before the call ends."
    ),
    "pain_not_quantified": (
        "A surfaced pain must be quantified — hours, percent, or euros."
    ),
    "price_before_value": (
        "Price is named after value is quantified, never before."
    ),
    "no_number_named": (
        "Every call needs at least one concrete number — hours saved, "
        "percent, or price."
    ),
    "unconditioned_discount": (
        "A discount is traded for a concession, never given away."
    ),
    "no_next_step": (
        "Every call ends with a concrete next step — date, time, owner."
    ),
    "vague_next_step": (
        "A next step without a date and owner is not a next step."
    ),
}

# Brutal-mentor register: terse, direct, names the moment, no softening.
# `{ts}` is the M:SS offset of the cited moment.
_DETECTION_COACHING = {
    "missed_objection": (
        "Einwand bei {ts} komplett überhört — das Gespräch lief weiter, "
        "als wäre nichts gesagt worden. Genau dort kippt der Deal. Erst "
        "anerkennen, dann beantworten."
    ),
    "unresolved_objection_at_end": (
        "Einwand bei {ts} angesprochen, aber nie aufgelöst. Das Gespräch "
        "endete mit einem offenen Einwand im Raum — der Deal auch."
    ),
    "pain_not_quantified": (
        "Schmerzpunkte benannt, aber nie beziffert. Ohne Zahl bleibt der "
        "Schmerz eine Anekdote, keine Kaufbegründung."
    ),
    "price_before_value": (
        "Preis bei {ts} genannt, bevor irgendein Wert beziffert war. Wer "
        "den Preis vor dem Wert nennt, verhandelt aus der Defensive."
    ),
    "no_number_named": (
        "Kein einziger konkreter Wert im ganzen Gespräch — keine Stunden, "
        "kein Prozent, kein Euro. Ohne Zahl gibt es keinen Business Case."
    ),
    "unconditioned_discount": (
        "Rabatt bei {ts} verschenkt — ohne Gegenfrage, ohne Bedingung, "
        "ohne Gegenleistung. Jeder Nachlass braucht einen Gegenwert."
    ),
    "no_next_step": (
        "Das Gespräch endete ohne einen einzigen konkreten nächsten "
        "Schritt — kein Termin, kein Datum, kein Verantwortlicher. So "
        "stirbt der Deal im Kalender."
    ),
    "vague_next_step": (
        "Der \"nächste Schritt\" bei {ts} ist keiner: kein Datum, keine "
        "Uhrzeit, keine Verbindlichkeit. \"Ich melde mich\" ist das Ende "
        "der meisten Deals."
    ),
}

# What a strong rep says at the cited moment. These are model
# suggestions, never evidence; the replay block types them as such.
_DETECTION_SUGGESTED_LINE = {
    "missed_objection": (
        "'Verstehe — das ist ein wichtiger Punkt. Bevor wir weitermachen: "
        "Was genau steckt hinter dem Einwand?'"
    ),
    "unresolved_objection_at_end": (
        "'Bevor wir abschließen: Ihr Einwand steht noch im Raum. Was "
        "müssten Sie sehen, damit das für Sie gelöst ist?'"
    ),
    "pain_not_quantified": (
        "'Was kostet Sie das heute konkret — Stunden pro Woche, Euro pro "
        "Monat? Lassen Sie uns das gemeinsam beziffern.'"
    ),
    "price_before_value": (
        "'Bevor wir über den Preis sprechen: Lassen Sie uns festhalten, "
        "was das für Sie konkret bringt — dann ordnen wir den Preis ein.'"
    ),
    "no_number_named": (
        "'Vergleichbare Teams sparen damit rund sechs Stunden pro Woche — "
        "was wäre das bei Ihnen in Euro?'"
    ),
    "unconditioned_discount": (
        "'Beim Preis kann ich mich bewegen — wenn wir im Gegenzug heute "
        "den Starttermin festmachen. Passt das?'"
    ),
    "no_next_step": (
        "'Bevor wir auflegen: Könnten wir Donnerstag 14 Uhr oder Freitag "
        "10 Uhr für die nächsten 20 Minuten einplanen?'"
    ),
    "vague_next_step": (
        "'Statt dass ich mich \"irgendwann melde\": Passt Ihnen Dienstag "
        "10 Uhr für 30 Minuten? Ich schicke die Einladung sofort raus.'"
    ),
}

_SUGGESTION_NOTE = "Vorschlag des Modells — kein Zitat aus diesem Gespräch."


def _fmt_ts(seconds: float | int | None) -> str:
    if seconds is None:
        return "?"
    total = int(float(seconds))
    return f"{total // 60}:{total % 60:02d}"


def _event_index(event_timeline: dict[str, Any] | None) -> dict[str, dict]:
    if not event_timeline:
        return {}
    return {
        e["event_id"]: e
        for e in event_timeline.get("flat") or []
        if e.get("event_id")
    }


def _resolve_moment(
    cited_event_ids: list[str], events: dict[str, dict]
) -> dict[str, Any] | None:
    """The quoted transcript moment for the first resolvable citation."""
    for eid in cited_event_ids:
        ev = events.get(eid)
        if ev is None:
            continue
        return {
            "event_id": eid,
            "timestamp_seconds": ev.get("timestamp_seconds"),
            "speaker": ev.get("speaker"),
            "verbatim_quote": ev.get("verbatim_quote"),
        }
    return None


# ---------------------------------------------------------------------------
# Candidate collection
# ---------------------------------------------------------------------------


def _candidates_from_detections(
    derived_findings: list[dict[str, Any]] | None,
    events: dict[str, dict],
) -> list[dict[str, Any]]:
    candidates = []
    for finding in derived_findings or []:
        key = finding.get("detection_type")
        if key not in _DETECTION_LEVERAGE:
            continue
        cited = list(finding.get("cited_event_ids") or [])
        ts = (finding.get("metadata") or {}).get("timestamp_seconds")
        if ts is None and cited:
            first = events.get(cited[0]) or {}
            ts = first.get("timestamp_seconds")
        candidates.append({
            "source": "derived_detection",
            "key": key,
            "severity": finding.get("severity") or "high",
            "rubric_anchor": _DETECTION_ANCHOR[key],
            "summary": finding.get("summary") or "",
            "coaching_text": _DETECTION_COACHING[key].format(ts=_fmt_ts(ts)),
            "cited_event_ids": cited,
            "timestamp_seconds": ts,
            "leverage": _DETECTION_LEVERAGE[key],
        })
    return candidates


def _candidates_from_rubric(
    rubric_output: dict[str, Any] | None,
    events: dict[str, dict],
) -> list[dict[str, Any]]:
    """Failed rubric items: final no → high severity, partial → medium."""
    if not rubric_output:
        return []
    items_meta = {m.get("id"): m for m in rubric_output.get("items") or []}
    candidates = []
    for entry in rubric_output.get("assessments") or []:
        assessment = entry.get("assessment")
        if assessment not in ("no", "partial"):
            continue
        item_id = entry.get("item_id") or ""
        meta = items_meta.get(item_id) or {}
        anchor = entry.get("rubric_anchor") or meta.get("description") or ""
        cited = list(entry.get("cited_event_ids") or [])
        ts = None
        if cited:
            first = events.get(cited[0]) or {}
            ts = first.get("timestamp_seconds")
        verdict = "Nicht erfüllt" if assessment == "no" else "Nur teilweise erfüllt"
        candidates.append({
            "source": "rubric_item",
            "key": item_id,
            "severity": "high" if assessment == "no" else "medium",
            "rubric_anchor": anchor,
            "summary": (entry.get("rationale") or "").strip(),
            "coaching_text": f"{verdict}: {anchor}",
            "cited_event_ids": cited,
            "timestamp_seconds": ts,
            "leverage": float(meta.get("weight") or 1.0),
        })
    return candidates


def _signal_candidate(
    key: str,
    *,
    severity: str,
    summary: str,
    cited_event_ids: list[str],
    timestamp_seconds: float | None,
) -> dict[str, Any]:
    return {
        "source": "timeline_signal",
        "key": key,
        "severity": severity,
        "rubric_anchor": _DETECTION_ANCHOR[key],
        "summary": summary,
        "coaching_text": _DETECTION_COACHING[key].format(
            ts=_fmt_ts(timestamp_seconds)
        ),
        "cited_event_ids": cited_event_ids,
        "timestamp_seconds": timestamp_seconds,
        "leverage": _DETECTION_LEVERAGE[key],
    }


def _event_speaker(ev: dict[str, Any]) -> str | None:
    """Speaker of an event; fixture quotes carry a 'Rep:'/'Prospect:' prefix."""
    speaker = ev.get("speaker")
    if speaker:
        return speaker
    quote = (ev.get("verbatim_quote") or "").lstrip()
    if quote.lower().startswith("rep:"):
        return "rep"
    if quote.lower().startswith("prospect:"):
        return "prospect"
    return None


def _quoted_prices(quote: str) -> list[float]:
    prices = []
    for raw in _PRICE_RE.findall(quote or ""):
        prices.append(float(raw.replace(".", "").replace(",", ".")))
    return prices


def _detect_price_drops(flat: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Unconditioned price drop (discount cave) over pricing mentions.

    Fires when the rep names a Euro figure below every price named so
    far, with no condition marker in the same turn — the discount was
    given away, not traded. A rep turn containing "wenn"/"im Gegenzug"/…
    is negotiation and never fires.
    """
    candidates = []
    floor: float | None = None
    pricing = sorted(
        (e for e in flat if e.get("type") == "pricing_mention"),
        key=lambda e: float(e.get("timestamp_seconds") or 0.0),
    )
    for ev in pricing:
        quote = ev.get("verbatim_quote") or ""
        prices = _quoted_prices(quote)
        if (
            prices
            and floor is not None
            and min(prices) < floor
            and _event_speaker(ev) == "rep"
            and not any(m in quote.lower() for m in _CONDITION_MARKERS)
        ):
            ts = ev.get("timestamp_seconds")
            drop_pct = round((1 - min(prices) / floor) * 100)
            candidates.append(_signal_candidate(
                "unconditioned_discount",
                severity="critical",
                summary=(
                    f"Rep dropped the price to {min(prices):g} EUR at "
                    f"{_fmt_ts(ts)} (−{drop_pct} % below the {floor:g} EUR "
                    f"named before) with no condition and no concession "
                    f"in return."
                ),
                cited_event_ids=[ev["event_id"]] if ev.get("event_id") else [],
                timestamp_seconds=ts,
            ))
        if prices:
            floor = min(prices) if floor is None else min(floor, min(prices))
    return candidates


def _detect_next_step_gap(flat: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """No real next step: either no rep commitment at all, or only
    commitments the extractor scored as vague (strength ≤ 0.3 — no date,
    no owner, no verbal contract)."""
    rep_commitments = [
        e for e in flat
        if e.get("type") == "commitment" and _event_speaker(e) != "prospect"
    ]
    if not rep_commitments:
        return [_signal_candidate(
            "no_next_step",
            severity="high",
            summary=(
                "The call ended without any next-step commitment from the "
                "rep — no date, no owner, nothing on the calendar."
            ),
            cited_event_ids=[],
            timestamp_seconds=None,
        )]
    best = max(rep_commitments, key=lambda e: float(e.get("strength") or 0.0))
    if float(best.get("strength") or 0.0) <= _VAGUE_COMMITMENT_MAX_STRENGTH:
        ts = best.get("timestamp_seconds")
        return [_signal_candidate(
            "vague_next_step",
            severity="high",
            summary=(
                f"The only next step offered (at {_fmt_ts(ts)}) is a vague "
                f"follow-up with no date or owner — commitment strength "
                f"{float(best.get('strength') or 0.0):.2f}."
            ),
            cited_event_ids=[best["event_id"]] if best.get("event_id") else [],
            timestamp_seconds=ts,
        )]
    return []


def _candidates_from_timeline(
    event_timeline: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Grounded patterns neither the rubric nor the detections carry yet."""
    flat = (event_timeline or {}).get("flat") or []
    candidates = []
    # Extractor-flagged unconditioned discounts, when the taxonomy
    # delivered them directly.
    for ev in flat:
        if ev.get("type") == "discount_moment" and ev.get("conditioned") is False:
            ts = ev.get("timestamp_seconds")
            candidates.append(_signal_candidate(
                "unconditioned_discount",
                severity="critical",
                summary=(
                    f"Discount given at {_fmt_ts(ts)} without any condition "
                    f"or concession in return."
                ),
                cited_event_ids=[ev["event_id"]] if ev.get("event_id") else [],
                timestamp_seconds=ts,
            ))
    # Price-drop fallback over pricing mentions (discount caves predate
    # the discount_moment event type in older timelines).
    if not candidates:
        candidates.extend(_detect_price_drops(flat))
    candidates.extend(_detect_next_step_gap(flat))
    return candidates


def _dedup(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge candidates that restate the same flaw.

    A detection-layer finding keeps priority over the rubric item it
    aliases (it carries the precise event citation); it borrows the
    rubric line as its anchor so the priority point still names the
    standard it violates. The aliased rubric candidate is dropped rather
    than listed twice. pain_not_quantified subsumes no_number_named —
    both state the same whole-call absence, the pain version with the
    sharper evidence.
    """
    detection_keys = {
        c["key"] for c in candidates if c["source"] != "rubric_item"
    }
    aliased_items = {
        item
        for det, items in _DETECTION_RUBRIC_ALIAS.items()
        if det in detection_keys
        for item in items
    }
    anchor_by_item = {
        c["key"]: c["rubric_anchor"]
        for c in candidates
        if c["source"] == "rubric_item"
    }
    merged = []
    for cand in candidates:
        if cand["source"] == "rubric_item" and cand["key"] in aliased_items:
            continue
        if (
            cand["key"] == "no_number_named"
            and "pain_not_quantified" in detection_keys
        ):
            continue
        if cand["source"] != "rubric_item":
            for item in _DETECTION_RUBRIC_ALIAS.get(cand["key"], ()):
                if anchor_by_item.get(item):
                    cand = {**cand, "rubric_anchor": anchor_by_item[item]}
                    break
        merged.append(cand)
    return merged


_SOURCE_TIER = {"derived_detection": 1, "timeline_signal": 1, "rubric_item": 0}


def _rank(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Total order: severity desc, detection layer before rubric misses,
    leverage desc, timestamp asc (cited moments before whole-call
    findings), key asc."""
    def sort_key(c: dict[str, Any]):
        ts = c.get("timestamp_seconds")
        return (
            -_SEVERITY_RANK.get(c.get("severity") or "", 0),
            -_SOURCE_TIER.get(c.get("source") or "", 0),
            -float(c.get("leverage") or 0.0),
            ts is None,
            float(ts) if ts is not None else 0.0,
            c.get("key") or "",
        )
    return sorted(candidates, key=sort_key)


# ---------------------------------------------------------------------------
# Should-have-said replay
# ---------------------------------------------------------------------------


def _build_replay(
    candidate: dict[str, Any], events: dict[str, dict]
) -> dict[str, Any]:
    """Attach the actual moment (evidence) + a strong rep's line (suggestion)."""
    if candidate["source"] == "rubric_item":
        item = item_by_id(candidate["key"])
        suggested = (item.good_example if item else None) or (
            f"Eine starke Antwort an dieser Stelle erfüllt: "
            f"{candidate['rubric_anchor']}"
        )
    else:
        key = candidate["key"]
        suggested = None
        for alias in _DETECTION_RUBRIC_ALIAS.get(key, ()):
            item = item_by_id(alias)
            if item and item.good_example:
                suggested = item.good_example
                break
        suggested = suggested or _DETECTION_SUGGESTED_LINE[key]
    return {
        "type": "model_suggestion",
        "is_evidence": False,
        "moment": _resolve_moment(candidate["cited_event_ids"], events),
        "suggested_line": suggested,
        "note": _SUGGESTION_NOTE,
    }


# ---------------------------------------------------------------------------
# Baselines (BetrVG-aware)
# ---------------------------------------------------------------------------


def build_baselines(
    current_overall: int | None,
    own_prior_scores: list[int],
    team_scores: list[int],
) -> dict[str, Any]:
    """Own-best-call and team-median deltas — aggregates only.

    BetrVG constraint: no per-rep ranking ever leaves this function. The
    inputs are anonymous score lists; the output carries two reference
    points and two deltas, never a list of reps or calls.
    """
    own_best = max(own_prior_scores) if own_prior_scores else None
    team_median = (
        round(float(statistics.median(team_scores)), 1) if team_scores else None
    )
    return {
        "own_best": {
            "score": own_best,
            "delta": (
                current_overall - own_best
                if current_overall is not None and own_best is not None
                else None
            ),
            "n_own": len(own_prior_scores),
        },
        "team_median": {
            "score": team_median,
            "delta": (
                round(current_overall - team_median, 1)
                if current_overall is not None and team_median is not None
                else None
            ),
            "n_team": len(team_scores),
        },
        # Schema-level invariant, asserted in tests: aggregates only,
        # no ranked-list surface (BetrVG §87 works-council constraint).
        "aggregates_only": True,
    }


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def build_synthesis(
    *,
    event_timeline: dict[str, Any] | None,
    derived_findings: list[dict[str, Any]] | None,
    rubric_output: dict[str, Any] | None,
    baselines: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the L5 synthesis payload for one call.

    `rubric_output` is the final post-critic payload (with `calibration`
    inside when Phase 4 ran). `baselines` comes from `build_baselines` —
    the caller owns the DB queries, this module stays pure.
    """
    events = _event_index(event_timeline)

    candidates = _dedup(
        _candidates_from_detections(derived_findings, events)
        + _candidates_from_rubric(rubric_output, events)
        + _candidates_from_timeline(event_timeline)
    )
    ranked = _rank(candidates)

    priority_point: dict[str, Any] | None = None
    remaining = ranked
    if ranked:
        top = dict(ranked[0])
        top["citation"] = _resolve_moment(top["cited_event_ids"], events)
        top["should_have_said"] = _build_replay(ranked[0], events)
        priority_point = top
        remaining = ranked[1:]

    calibration = (rubric_output or {}).get("calibration") or {}
    top_strengths = list(calibration.get("top_strengths") or [])
    praise = {
        "budget_cap": int(calibration.get("praise_budget_cap") or MAX_PRAISE_ITEMS),
        "total_justified": int(calibration.get("praise_items_total") or 0),
        "surfaced": top_strengths[: int(
            calibration.get("praise_budget_cap") or MAX_PRAISE_ITEMS
        )],
    }

    return {
        "version": SYNTHESIS_VERSION,
        "priority_point": priority_point,
        "ranked_findings": remaining,
        "praise": praise,
        "baselines": baselines,
    }
