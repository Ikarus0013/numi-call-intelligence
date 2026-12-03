"""Deal memory: the L6 cross-call layer (NUM-857, capability C8).

Deterministic functions over the per-call event timelines produced by
Phase 1. No LLM calls — pure logic over structured events, same contract
as derived_detections.py. Every artifact cites its source call + event
(verbatim_quote, event_id), so the citation chain that grounds per-call
coaching extends across the deal.

Artifacts
---------
claim_ledger    — every grounded claim from every call in the deal
                  (budget figures, timelines, stakeholders, competitors,
                  pains, commitments, rep promises), each citing its
                  source call + quote.
contradictions  — cross-call conflicts, quoted from both sides:
                  timeline_conflict ("call 2 said Q3, call 4 says Q1
                  next year"), budget_conflict (disjoint EUR ranges),
                  stakeholder_stance_conflict (champion <-> blocker flip).
what_changed    — diff between each pair of consecutive calls: new
                  stakeholders, stance changes, new competitors, budget /
                  timeline moves, new pains, commitments, promises.
promise_ledger  — every rep promise with addressed / not_addressed /
                  open status derived from later-call evidence, evidence
                  events cited.
prep brief      — pre-call brief rendered from ledger data only; every
                  line carries a claim reference, so ungrounded
                  generation is structurally impossible.

Input contract
--------------
``calls`` is a chronologically ordered list (oldest first — the caller
orders by call_date) of::

    {"call_id": str, "call_date": "YYYY-MM-DD" | None, "timeline": {...}}

where ``timeline`` is the persisted ``coaching_results.event_timeline``
shape (version 2: events_by_type + flat).

Normalisation is German-first and intentionally modest: quarters
("Q3", "drittes Quartal"), month names, explicit years, "nächstes Jahr",
and EUR amounts ("50.000 Euro", "30k €"). A claim whose quote does not
normalise simply never fires a contradiction — false negatives over
false positives, consistent with the V3 grounding ethos.
"""

from __future__ import annotations

import re
from typing import Any

MEMORY_VERSION = 1

# Claim-ledger categories <- event_timeline buckets. Buckets not listed
# here (questions, objections, consent moments, …) are per-call coaching
# concerns, not durable deal facts.
_BUCKET_TO_CATEGORY: dict[str, str] = {
    "budget_mentions": "budget",
    "timeline_statements": "timeline",
    "stakeholder_mentions": "stakeholder",
    "competitor_mentions": "competitor",
    "pricing_mentions": "pricing",
    "pain_points": "pain_point",
    "commitments": "commitment",
    "claims": "value_claim",
    "rep_promises": "rep_promise",
    "risk_statements": "risk",
}

# Event fields that are claim "attributes" (everything except the shared
# citation fields, which are lifted onto the claim itself).
_CITATION_FIELDS = {"event_id", "timestamp_seconds", "verbatim_quote", "speaker", "type"}


# ---------------------------------------------------------------------------
# Normalisers (pure, German-first)
# ---------------------------------------------------------------------------

_QUARTER_RE = re.compile(r"\bq\s*([1-4])\b", re.IGNORECASE)
_ORDINAL_QUARTER_RE = re.compile(
    r"\b(erste|zweite|dritte|vierte)[nms]?\s+quartal", re.IGNORECASE
)
_ORDINAL_QUARTERS = {"erste": 1, "zweite": 2, "dritte": 3, "vierte": 4}
_YEAR_RE = re.compile(r"\b(20\d{2})\b")
_NEXT_YEAR_RE = re.compile(r"\b(nächst\w*|kommend\w*)\s+jahr\w*", re.IGNORECASE)
_YEAR_END_RE = re.compile(r"jahresende|ende\s+des\s+jahres", re.IGNORECASE)
_MONTHS = {
    "januar": 1, "februar": 2, "märz": 3, "april": 4, "mai": 5, "juni": 6,
    "juli": 7, "august": 8, "september": 9, "oktober": 10, "november": 11,
    "dezember": 12,
}
_MONTH_RE = re.compile(
    r"\b(" + "|".join(_MONTHS) + r")\b", re.IGNORECASE
)


def _call_year(call_date: str | None) -> int | None:
    if not call_date:
        return None
    m = _YEAR_RE.search(str(call_date))
    return int(m.group(1)) if m else None


def parse_time_reference(quote: str, call_date: str | None) -> dict[str, Any] | None:
    """Parse a German time reference into a comparable month range.

    Returns ``{"kind", "label", "year", "start_index", "end_index"}`` where
    the indices are absolute month numbers (year*12 + month-1), or None when
    the quote does not normalise to a bounded period. The year resolves
    from an explicit 4-digit year, else "nächstes Jahr" relative to the
    call date, else the call-date year itself; without any of those the
    reference is not comparable and we return None.
    """
    explicit_year = _YEAR_RE.search(quote)
    base_year = _call_year(call_date)
    if explicit_year:
        year = int(explicit_year.group(1))
    elif base_year is None:
        return None
    elif _NEXT_YEAR_RE.search(quote):
        year = base_year + 1
    else:
        year = base_year

    quarter: int | None = None
    m = _QUARTER_RE.search(quote)
    if m:
        quarter = int(m.group(1))
    else:
        m = _ORDINAL_QUARTER_RE.search(quote)
        if m:
            quarter = _ORDINAL_QUARTERS[m.group(1).lower()]
        elif _YEAR_END_RE.search(quote):
            quarter = 4

    if quarter is not None:
        start = year * 12 + (quarter - 1) * 3
        return {
            "kind": "quarter",
            "label": f"Q{quarter} {year}",
            "year": year,
            "start_index": start,
            "end_index": start + 2,
        }

    m = _MONTH_RE.search(quote)
    if m:
        month = _MONTHS[m.group(1).lower()]
        # A bare month name without an explicit year or next-year marker
        # is ambiguous when it precedes the call month ("im Januar" said
        # in May means next January); resolve forward.
        if not explicit_year and not _NEXT_YEAR_RE.search(quote) and call_date:
            cm = re.match(r"(20\d{2})-(\d{2})", str(call_date))
            if cm and month < int(cm.group(2)):
                year += 1
        idx = year * 12 + (month - 1)
        return {
            "kind": "month",
            "label": f"{m.group(1).capitalize()} {year}",
            "year": year,
            "start_index": idx,
            "end_index": idx,
        }

    if explicit_year:
        return {
            "kind": "year",
            "label": str(year),
            "year": year,
            "start_index": year * 12,
            "end_index": year * 12 + 11,
        }
    return None


def periods_disjoint(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """True when two parsed time references cannot refer to the same period."""
    return a["end_index"] < b["start_index"] or b["end_index"] < a["start_index"]


_EUR_AMOUNT_RE = re.compile(
    r"(\d{1,3}(?:\.\d{3})+|\d+(?:,\d+)?)\s*(k)?\s*(?:€|euro\b|eur\b)"
    r"|€\s*(\d{1,3}(?:\.\d{3})+|\d+(?:,\d+)?)\s*(k)?",
    re.IGNORECASE,
)
# Bare dotted-thousands figure ("zwischen 30.000 und 50.000 Euro" — only
# the last number carries the currency word). Only consulted when the
# quote already contains a currency-marked amount; the thousands-dot
# requirement keeps seat counts and percentages out.
_BARE_DOTTED_AMOUNT_RE = re.compile(r"\d{1,3}(?:\.\d{3})+")


def parse_currency_range(quote: str) -> dict[str, Any] | None:
    """Extract EUR amounts ("50.000 Euro", "30k €", "€ 12.500") as a range.

    Returns ``{"amounts_eur", "min_eur", "max_eur"}`` or None when no EUR
    figure is present. Multiple amounts ("zwischen 30.000 und 50.000 Euro")
    become a min..max range so overlap checks stay conservative.
    """
    amounts: list[float] = []
    for m in _EUR_AMOUNT_RE.finditer(quote):
        raw = m.group(1) or m.group(3)
        kilo = m.group(2) or m.group(4)
        if raw is None:
            continue
        value = float(raw.replace(".", "").replace(",", "."))
        if kilo:
            value *= 1000
        amounts.append(value)
    if not amounts:
        return None
    for m in _BARE_DOTTED_AMOUNT_RE.finditer(quote):
        value = float(m.group(0).replace(".", ""))
        if value not in amounts:
            amounts.append(value)
    return {
        "amounts_eur": sorted(amounts),
        "min_eur": min(amounts),
        "max_eur": max(amounts),
    }


def ranges_disjoint(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return a["max_eur"] < b["min_eur"] or b["max_eur"] < a["min_eur"]


# Minimal German stopword set for promise/pain matching. Only needs to
# strip function words that would otherwise create spurious overlaps.
_STOPWORDS = {
    "aber", "alle", "also", "auch", "bald", "beim", "bis", "dann", "dass",
    "dem", "den", "der", "des", "die", "diese", "dieser", "dieses", "doch",
    "eine", "einem", "einen", "einer", "eines", "für", "habe", "haben",
    "hat", "hatte", "ich", "ihnen", "ihre", "ihrem", "ihren", "ihrer",
    "ist", "kann", "können", "mal", "mehr", "mich", "mit", "nach", "nicht",
    "noch", "nur", "ohne", "schon", "sehr", "sich", "sie", "sind", "über",
    "uns", "unser", "unsere", "unserem", "unseren", "unserer", "und",
    "vom", "von", "vor", "war", "weil", "wenn", "werden", "wieder", "wir",
    "wird", "würde", "würden", "zum", "zur",
}

_TOKEN_RE = re.compile(r"[a-zA-ZäöüÄÖÜß][\w\-]*", re.UNICODE)


def _content_tokens(text: str) -> set[str]:
    """Casefolded content tokens; hyphenated compounds also yield their parts."""
    tokens: set[str] = set()
    for raw in _TOKEN_RE.findall(text):
        tok = raw.casefold().strip("-")
        if not tok:
            continue
        parts = [tok] + [p for p in tok.split("-") if tok != p]
        for part in parts:
            if len(part) >= 4 and part not in _STOPWORDS:
                tokens.add(part)
    return tokens


def _token_match(promise_tokens: set[str], candidate_tokens: set[str]) -> list[str]:
    """Shared tokens if the overlap is strong enough to count as evidence.

    A match needs either one shared anchor token (>= 6 chars — German
    compound nouns like "roi-berechnung" or "preisliste" are how promised
    artifacts get named) or two shared tokens of >= 4 chars. Returns the
    matched tokens (audit trail) or an empty list.
    """
    shared = promise_tokens & candidate_tokens
    if any(len(t) >= 6 for t in shared) or len(shared) >= 2:
        return sorted(shared)
    return []


def _stakeholder_key(name_or_role: str) -> str:
    return " ".join(name_or_role.casefold().split())


# ---------------------------------------------------------------------------
# Claim ledger
# ---------------------------------------------------------------------------

def _normalize_claim(category: str, event: dict[str, Any], call_date: str | None) -> dict[str, Any] | None:
    quote = event.get("verbatim_quote") or ""
    if category == "timeline":
        return parse_time_reference(quote, call_date)
    if category in ("budget", "pricing"):
        return parse_currency_range(quote)
    if category == "stakeholder":
        name = event.get("name_or_role")
        return {"stakeholder_key": _stakeholder_key(name)} if name else None
    if category == "competitor":
        name = event.get("name")
        return {"competitor_key": _stakeholder_key(name)} if name else None
    return None


def build_claim_ledger(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Collect every durable claim across the deal's calls, fully cited.

    ``calls`` must be chronologically ordered (oldest first); call_index
    is 1-based position in that order.
    """
    claims: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for idx, call in enumerate(calls, start=1):
        timeline = call.get("timeline") or {}
        buckets = timeline.get("events_by_type") or {}
        for bucket, category in _BUCKET_TO_CATEGORY.items():
            for event in buckets.get(bucket) or []:
                event_id = event.get("event_id") or f"{bucket}_{len(claims)}"
                attributes = {
                    k: v for k, v in event.items() if k not in _CITATION_FIELDS
                }
                claims.append({
                    "claim_id": f"c{idx:02d}_{event_id}",
                    "category": category,
                    "call_id": call.get("call_id"),
                    "call_index": idx,
                    "call_date": call.get("call_date"),
                    "source_event_id": event_id,
                    "quote": event.get("verbatim_quote") or "",
                    "speaker": event.get("speaker") or "unknown",
                    "timestamp_seconds": event.get("timestamp_seconds"),
                    "attributes": attributes,
                    "normalized": _normalize_claim(category, event, call.get("call_date")),
                })
                counts[category] = counts.get(category, 0) + 1

    # Chronological within the deal: by call order, then in-call timestamp.
    claims.sort(key=lambda c: (c["call_index"], float(c["timestamp_seconds"] or 0.0)))
    return {"claims": claims, "counts_by_category": dict(sorted(counts.items()))}


def _claim_ref(claim: dict[str, Any]) -> dict[str, Any]:
    """The citation slice of a claim — what contradictions/diffs/briefs embed."""
    return {
        "claim_id": claim["claim_id"],
        "call_id": claim["call_id"],
        "call_index": claim["call_index"],
        "call_date": claim["call_date"],
        "quote": claim["quote"],
        "speaker": claim["speaker"],
        "normalized": claim["normalized"],
    }


# ---------------------------------------------------------------------------
# Contradiction detection
# ---------------------------------------------------------------------------

def detect_contradictions(claim_ledger: dict[str, Any]) -> list[dict[str, Any]]:
    """Cross-call conflicts, each quoted from both sides.

    Chain comparison: within a topic group, each parseable claim is
    compared against the most recent prior parseable claim from an
    earlier call. "Q3" in call 1 and call 2 followed by "Q1 nächstes
    Jahr" in call 4 therefore fires exactly once (call 2 vs call 4).
    Same-call conflicts are a per-call concern and never fire here.
    """
    claims = claim_ledger.get("claims") or []
    contradictions: list[dict[str, Any]] = []

    def _emit(kind: str, topic: str, earlier: dict[str, Any], later: dict[str, Any], summary: str) -> None:
        contradictions.append({
            "contradiction_id": f"contra_{len(contradictions) + 1:03d}",
            "kind": kind,
            "topic": topic,
            "earlier": _claim_ref(earlier),
            "later": _claim_ref(later),
            "summary": summary,
        })

    # Timeline conflicts, grouped by what the statement refers to.
    timeline_groups: dict[str, list[dict[str, Any]]] = {}
    for c in claims:
        if c["category"] == "timeline" and c["normalized"]:
            refers_to = c["attributes"].get("refers_to") or "other"
            timeline_groups.setdefault(refers_to, []).append(c)
    for refers_to, group in sorted(timeline_groups.items()):
        prev: dict[str, Any] | None = None
        for c in group:
            if (
                prev is not None
                and c["call_index"] > prev["call_index"]
                and periods_disjoint(prev["normalized"], c["normalized"])
            ):
                _emit(
                    "timeline_conflict",
                    refers_to,
                    prev,
                    c,
                    f"Call {prev['call_index']} placed the {refers_to} in "
                    f"{prev['normalized']['label']}; call {c['call_index']} "
                    f"says {c['normalized']['label']}.",
                )
            prev = c

    # Budget conflicts: disjoint EUR ranges across calls.
    prev_budget: dict[str, Any] | None = None
    for c in claims:
        if c["category"] != "budget" or not c["normalized"]:
            continue
        if (
            prev_budget is not None
            and c["call_index"] > prev_budget["call_index"]
            and ranges_disjoint(prev_budget["normalized"], c["normalized"])
        ):
            _emit(
                "budget_conflict",
                "budget",
                prev_budget,
                c,
                f"Call {prev_budget['call_index']} named "
                f"{prev_budget['normalized']['max_eur']:,.0f} EUR; call "
                f"{c['call_index']} names {c['normalized']['max_eur']:,.0f} EUR.",
            )
        prev_budget = c

    # Stakeholder stance flips: champion <-> blocker only. neutral/unknown
    # transitions are what-changed material, not contradictions.
    stance_by_key: dict[str, dict[str, Any]] = {}
    for c in claims:
        if c["category"] != "stakeholder" or not c["normalized"]:
            continue
        key = c["normalized"]["stakeholder_key"]
        stance = c["attributes"].get("stance")
        prev = stance_by_key.get(key)
        if (
            prev is not None
            and c["call_index"] > prev["call_index"]
            and {prev["attributes"].get("stance"), stance} == {"champion", "blocker"}
        ):
            _emit(
                "stakeholder_stance_conflict",
                key,
                prev,
                c,
                f"Call {prev['call_index']} described {key} as "
                f"{prev['attributes'].get('stance')}; call {c['call_index']} "
                f"describes them as {stance}.",
            )
        if stance in ("champion", "neutral", "blocker"):
            stance_by_key[key] = c
    return contradictions


# ---------------------------------------------------------------------------
# What-changed diff
# ---------------------------------------------------------------------------

def compute_what_changed(claim_ledger: dict[str, Any]) -> list[dict[str, Any]]:
    """Diff between each pair of consecutive calls, ledger-grounded.

    Each entry covers one transition (call i -> call i+1) and lists typed
    changes, every change citing the claims behind it.
    """
    claims = claim_ledger.get("claims") or []
    if not claims:
        return []
    max_index = max(c["call_index"] for c in claims)
    by_call: dict[int, list[dict[str, Any]]] = {}
    for c in claims:
        by_call.setdefault(c["call_index"], []).append(c)

    def _call_meta(idx: int) -> dict[str, Any]:
        for c in claims:
            if c["call_index"] == idx:
                return {"call_id": c["call_id"], "call_date": c["call_date"]}
        return {"call_id": None, "call_date": None}

    diffs: list[dict[str, Any]] = []
    for to_idx in range(2, max_index + 1):
        prior = [c for c in claims if c["call_index"] < to_idx]
        current = by_call.get(to_idx, [])
        changes: list[dict[str, Any]] = []

        def _add(change_type: str, summary: str, claim: dict[str, Any], previous: dict[str, Any] | None = None) -> None:
            entry = {"change_type": change_type, "summary": summary, "claim": _claim_ref(claim)}
            if previous is not None:
                entry["previous"] = _claim_ref(previous)
            changes.append(entry)

        # Stakeholders: new faces and stance moves.
        prior_stakeholders: dict[str, dict[str, Any]] = {}
        for c in prior:
            if c["category"] == "stakeholder" and c["normalized"]:
                prior_stakeholders[c["normalized"]["stakeholder_key"]] = c
        for c in current:
            if c["category"] != "stakeholder" or not c["normalized"]:
                continue
            key = c["normalized"]["stakeholder_key"]
            prev = prior_stakeholders.get(key)
            if prev is None:
                _add("new_stakeholder", f"New stakeholder mentioned: {key}.", c)
            else:
                old, new = prev["attributes"].get("stance"), c["attributes"].get("stance")
                if old != new and "unknown" not in (old, new):
                    _add(
                        "stakeholder_stance_changed",
                        f"Stance of {key} moved from {old} to {new}.",
                        c,
                        previous=prev,
                    )

        # Competitors entering the deal.
        prior_competitors = {
            c["normalized"]["competitor_key"]
            for c in prior
            if c["category"] == "competitor" and c["normalized"]
        }
        for c in current:
            if c["category"] == "competitor" and c["normalized"]:
                key = c["normalized"]["competitor_key"]
                if key not in prior_competitors:
                    _add("new_competitor", f"New competitor in play: {key}.", c)

        # Budget moves: latest prior parseable figure vs this call's.
        prior_budget = next(
            (c for c in reversed(prior) if c["category"] == "budget" and c["normalized"]),
            None,
        )
        for c in current:
            if c["category"] != "budget" or not c["normalized"]:
                continue
            if prior_budget is not None and c["normalized"]["amounts_eur"] != prior_budget["normalized"]["amounts_eur"]:
                _add(
                    "budget_value_changed",
                    f"Budget figure moved from "
                    f"{prior_budget['normalized']['max_eur']:,.0f} EUR to "
                    f"{c['normalized']['max_eur']:,.0f} EUR.",
                    c,
                    previous=prior_budget,
                )
            prior_budget = c

        # Timeline moves per refers_to group.
        for c in current:
            if c["category"] != "timeline" or not c["normalized"]:
                continue
            refers_to = c["attributes"].get("refers_to") or "other"
            prev = next(
                (
                    p for p in reversed(prior)
                    if p["category"] == "timeline" and p["normalized"]
                    and (p["attributes"].get("refers_to") or "other") == refers_to
                ),
                None,
            )
            if prev is not None and (
                prev["normalized"]["start_index"] != c["normalized"]["start_index"]
                or prev["normalized"]["end_index"] != c["normalized"]["end_index"]
            ):
                _add(
                    "timeline_changed",
                    f"The {refers_to} timeline moved from "
                    f"{prev['normalized']['label']} to {c['normalized']['label']}.",
                    c,
                    previous=prev,
                )

        # New pain points: no prior pain shares enough tokens.
        prior_pain_tokens = [
            _content_tokens(c["quote"]) for c in prior if c["category"] == "pain_point"
        ]
        for c in current:
            if c["category"] != "pain_point":
                continue
            tokens = _content_tokens(c["quote"])
            if not any(_token_match(tokens, prev) for prev in prior_pain_tokens):
                _add("new_pain_point", "New pain point surfaced.", c)

        # Next steps and promises made on this call.
        for c in current:
            if c["category"] == "commitment":
                _add("new_commitment", "New next step agreed.", c)
            elif c["category"] == "rep_promise":
                _add("rep_promise_made", "Rep made a promise on this call.", c)

        diffs.append({
            "from_call_index": to_idx - 1,
            "to_call_index": to_idx,
            "from_call": _call_meta(to_idx - 1),
            "to_call": _call_meta(to_idx),
            "changes": changes,
        })
    return diffs


# ---------------------------------------------------------------------------
# Promise ledger
# ---------------------------------------------------------------------------

def build_promise_ledger(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Track every rep promise to addressed / not_addressed / open.

    A promise is *addressed* when any event on a later call (any bucket,
    any speaker — a prospect saying thanks for the materials counts as
    much as the rep referencing it) shares enough content tokens with the promise
    quote (see _token_match). Matching is deterministic and the matched
    tokens are part of the evidence, so every verdict is auditable.
    *open* means no later call exists yet to check against.
    """
    ledger: list[dict[str, Any]] = []
    for idx, call in enumerate(calls, start=1):
        timeline = call.get("timeline") or {}
        promises = (timeline.get("events_by_type") or {}).get("rep_promises") or []
        for promise in promises:
            event_id = promise.get("event_id") or "prom"
            promise_tokens = _content_tokens(promise.get("verbatim_quote") or "")
            evidence: list[dict[str, Any]] = []
            has_later_call = idx < len(calls)
            for later_idx in range(idx + 1, len(calls) + 1):
                later = calls[later_idx - 1]
                later_flat = (later.get("timeline") or {}).get("flat") or []
                for event in later_flat:
                    matched = _token_match(
                        promise_tokens, _content_tokens(event.get("verbatim_quote") or "")
                    )
                    if matched:
                        evidence.append({
                            "call_id": later.get("call_id"),
                            "call_index": later_idx,
                            "call_date": later.get("call_date"),
                            "event_id": event.get("event_id"),
                            "event_type": event.get("type"),
                            "quote": event.get("verbatim_quote") or "",
                            "speaker": event.get("speaker") or "unknown",
                            "matched_tokens": matched,
                        })
            if evidence:
                status = "addressed"
            elif has_later_call:
                status = "not_addressed"
            else:
                status = "open"
            ledger.append({
                "promise_id": f"c{idx:02d}_{event_id}",
                "call_id": call.get("call_id"),
                "call_index": idx,
                "call_date": call.get("call_date"),
                "source_event_id": event_id,
                "quote": promise.get("verbatim_quote") or "",
                "timestamp_seconds": promise.get("timestamp_seconds"),
                "promise_type": promise.get("promise_type"),
                "has_deadline": promise.get("has_deadline"),
                "status": status,
                "evidence": evidence,
            })
    return ledger


# ---------------------------------------------------------------------------
# Memory document
# ---------------------------------------------------------------------------

def build_deal_memory(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Build the full deal-memory document from ordered per-call timelines."""
    claim_ledger = build_claim_ledger(calls)
    return {
        "version": MEMORY_VERSION,
        "call_count": len(calls),
        "built_from_call_ids": [str(c.get("call_id")) for c in calls],
        "calls": [
            {"call_id": str(c.get("call_id")), "call_index": i, "call_date": c.get("call_date")}
            for i, c in enumerate(calls, start=1)
        ],
        "claim_ledger": claim_ledger,
        "contradictions": detect_contradictions(claim_ledger),
        "what_changed": compute_what_changed(claim_ledger),
        "promise_ledger": build_promise_ledger(calls),
    }


# ---------------------------------------------------------------------------
# Prep brief — rendered from ledger data only
# ---------------------------------------------------------------------------

def build_prep_brief(memory: dict[str, Any]) -> dict[str, Any]:
    """Assemble the pre-call brief from the persisted memory document.

    Every item embeds a claim/promise reference (claim_id + quote + call),
    so nothing in the brief can exist without a grounded ledger entry.
    """
    claims = (memory.get("claim_ledger") or {}).get("claims") or []

    latest_budget = next(
        (c for c in reversed(claims) if c["category"] == "budget"), None
    )
    latest_timeline_by_topic: dict[str, dict[str, Any]] = {}
    for c in claims:
        if c["category"] == "timeline":
            topic = (c.get("attributes") or {}).get("refers_to") or "other"
            latest_timeline_by_topic[topic] = c
    latest_stakeholder_by_key: dict[str, dict[str, Any]] = {}
    competitors_by_key: dict[str, dict[str, Any]] = {}
    for c in claims:
        if c["category"] == "stakeholder" and c["normalized"]:
            latest_stakeholder_by_key[c["normalized"]["stakeholder_key"]] = c
        elif c["category"] == "competitor" and c["normalized"]:
            competitors_by_key.setdefault(c["normalized"]["competitor_key"], c)

    last_index = memory.get("call_count") or 0
    last_call_commitments = [
        _claim_ref(c)
        for c in claims
        if c["category"] == "commitment" and c["call_index"] == last_index
    ]
    promise_ledger = memory.get("promise_ledger") or []
    what_changed = memory.get("what_changed") or []

    return {
        "version": MEMORY_VERSION,
        "call_count": memory.get("call_count"),
        "built_from_call_ids": memory.get("built_from_call_ids"),
        "sections": {
            "current_state": {
                "budget": _claim_ref(latest_budget) if latest_budget else None,
                "timelines": [
                    {"topic": topic, "claim": _claim_ref(c)}
                    for topic, c in sorted(latest_timeline_by_topic.items())
                ],
                "stakeholders": [
                    {
                        "stakeholder": key,
                        "stance": (c.get("attributes") or {}).get("stance"),
                        "claim": _claim_ref(c),
                    }
                    for key, c in sorted(latest_stakeholder_by_key.items())
                ],
                "competitors": [
                    {"competitor": key, "claim": _claim_ref(c)}
                    for key, c in sorted(competitors_by_key.items())
                ],
            },
            "open_contradictions": memory.get("contradictions") or [],
            "unkept_promises": [
                p for p in promise_ledger if p["status"] == "not_addressed"
            ],
            "open_promises": [p for p in promise_ledger if p["status"] == "open"],
            "last_call_commitments": last_call_commitments,
            "last_call_changes": what_changed[-1]["changes"] if what_changed else [],
        },
    }


def _cite(ref: dict[str, Any]) -> str:
    return f"Call {ref['call_index']}: \"{ref['quote']}\""


def render_prep_brief_markdown(brief: dict[str, Any]) -> str:
    """German markdown rendering of the brief. Pure template over ledger
    references; the only strings not quoted from the ledger are section
    headings and connective copy."""
    s = brief["sections"]
    lines = [
        "# Vorbereitung auf den nächsten Call",
        "",
        f"Stand aus {brief.get('call_count')} Calls.",
        "",
        "## Aktueller Stand",
    ]
    state = s["current_state"]
    if state["budget"]:
        lines.append(f"- Budget. {_cite(state['budget'])}")
    for entry in state["timelines"]:
        lines.append(f"- Zeitplan ({entry['topic']}). {_cite(entry['claim'])}")
    for entry in state["stakeholders"]:
        stance = entry.get("stance") or "unknown"
        lines.append(
            f"- Stakeholder {entry['stakeholder']} ({stance}). {_cite(entry['claim'])}"
        )
    for entry in state["competitors"]:
        lines.append(f"- Wettbewerber {entry['competitor']}. {_cite(entry['claim'])}")
    if not any(
        (state["budget"], state["timelines"], state["stakeholders"], state["competitors"])
    ):
        lines.append("- Keine belegten Stammdaten im Ledger.")

    if s["open_contradictions"]:
        lines += ["", "## Widersprüche klären"]
        for contra in s["open_contradictions"]:
            lines.append(
                f"- {_cite(contra['earlier'])} vs. {_cite(contra['later'])}"
            )

    if s["unkept_promises"] or s["open_promises"]:
        lines += ["", "## Offene Zusagen"]
        for p in s["unkept_promises"]:
            lines.append(
                f"- Bisher nicht adressiert. Call {p['call_index']}: \"{p['quote']}\""
            )
        for p in s["open_promises"]:
            lines.append(
                f"- Aus dem letzten Call, noch offen. Call {p['call_index']}: \"{p['quote']}\""
            )

    if s["last_call_commitments"]:
        lines += ["", "## Vereinbarte nächste Schritte"]
        for ref in s["last_call_commitments"]:
            lines.append(f"- {_cite(ref)}")

    if s["last_call_changes"]:
        lines += ["", "## Was sich zuletzt geändert hat"]
        for change in s["last_call_changes"]:
            lines.append(f"- {change['summary']} {_cite(change['claim'])}")

    return "\n".join(lines) + "\n"
