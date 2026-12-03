"""NUM-857: deal memory — claim ledger, contradictions, what-changed,
promise ledger, prep brief.

Pure-function tests over the multi-call synthetic deal fixture
(tests/fixtures/v3_deal_memory/), which is also the P6 eval fixture.
No LLM, no DB — the layer is deterministic over event timelines.
"""

from __future__ import annotations

import re

import pytest

from app.services.coaching_v2.deal_memory import (
    build_deal_memory,
    build_prep_brief,
    parse_currency_range,
    parse_time_reference,
    periods_disjoint,
    render_prep_brief_markdown,
)
from tests.fixtures.v3_deal_memory import DEAL_MEMORY_FIXTURE


def _fixture_calls() -> list[dict]:
    return [
        {"call_id": c.call_id, "call_date": c.call_date, "timeline": c.timeline}
        for c in DEAL_MEMORY_FIXTURE.calls
    ]


@pytest.fixture(scope="module")
def memory() -> dict:
    return build_deal_memory(_fixture_calls())


# ---------------------------------------------------------------------------
# Normalisers
# ---------------------------------------------------------------------------

class TestTimeReferenceParsing:
    def test_quarter_in_call_year(self):
        ref = parse_time_reference("Die Entscheidung soll im Q3 fallen.", "2026-04-14")
        assert ref["kind"] == "quarter"
        assert ref["label"] == "Q3 2026"

    def test_quarter_next_year(self):
        ref = parse_time_reference(
            "Die Entscheidung fällt jetzt erst im Q1 nächsten Jahres.", "2026-05-26"
        )
        assert ref["label"] == "Q1 2027"

    def test_ordinal_quarter_with_explicit_year(self):
        ref = parse_time_reference("im dritten Quartal 2027", "2026-05-26")
        assert ref["label"] == "Q3 2027"

    def test_bare_month_resolves_forward(self):
        ref = parse_time_reference("im Januar starten wir", "2026-05-26")
        assert ref["kind"] == "month"
        assert ref["year"] == 2027

    def test_year_end(self):
        ref = parse_time_reference("spätestens zum Jahresende", "2026-05-26")
        assert ref["label"] == "Q4 2026"

    def test_vague_reference_does_not_parse(self):
        assert parse_time_reference("irgendwann demnächst", "2026-05-26") is None

    def test_no_call_date_needs_explicit_year(self):
        assert parse_time_reference("im Q3", None) is None
        assert parse_time_reference("im Q3 2027", None)["label"] == "Q3 2027"

    def test_disjoint(self):
        q3 = parse_time_reference("im Q3", "2026-04-14")
        q1_next = parse_time_reference("im Q1 nächsten Jahres", "2026-04-14")
        september = parse_time_reference("im September", "2026-04-14")
        assert periods_disjoint(q3, q1_next)
        # September lies inside Q3 — overlapping periods are not conflicts.
        assert not periods_disjoint(q3, september)


class TestCurrencyParsing:
    def test_dotted_thousands(self):
        ref = parse_currency_range("Wir haben dafür rund 50.000 Euro pro Jahr eingeplant.")
        assert ref["amounts_eur"] == [50000.0]

    def test_k_suffix_and_symbol(self):
        assert parse_currency_range("etwa 30k €")["amounts_eur"] == [30000.0]
        assert parse_currency_range("€ 12.500 einmalig")["amounts_eur"] == [12500.0]

    def test_range_spans_min_max(self):
        ref = parse_currency_range("zwischen 30.000 und 50.000 Euro")
        assert ref["min_eur"] == 30000.0
        assert ref["max_eur"] == 50000.0

    def test_no_amount(self):
        assert parse_currency_range("Das Budget steht noch nicht fest.") is None


# ---------------------------------------------------------------------------
# Claim ledger
# ---------------------------------------------------------------------------

class TestClaimLedger:
    def test_every_claim_cites_source_call_and_quote(self, memory):
        claims = memory["claim_ledger"]["claims"]
        assert claims
        call_ids = {c.call_id for c in DEAL_MEMORY_FIXTURE.calls}
        for claim in claims:
            assert claim["call_id"] in call_ids
            assert claim["quote"].strip()
            assert claim["source_event_id"]
            assert 1 <= claim["call_index"] <= len(DEAL_MEMORY_FIXTURE.calls)

    def test_quotes_are_verbatim_from_source_events(self, memory):
        quotes_by_call: dict[str, set[str]] = {}
        for call in DEAL_MEMORY_FIXTURE.calls:
            quotes_by_call[call.call_id] = {
                e["verbatim_quote"] for e in call.timeline["flat"]
            }
        for claim in memory["claim_ledger"]["claims"]:
            assert claim["quote"] in quotes_by_call[claim["call_id"]]

    def test_only_durable_categories_enter_the_ledger(self, memory):
        # The call-3 price objection quotes 30.000 Euro but objections are
        # per-call coaching material, not deal facts.
        categories = {c["category"] for c in memory["claim_ledger"]["claims"]}
        assert "objection" not in categories
        assert {"budget", "timeline", "stakeholder", "competitor",
                "pain_point", "commitment", "rep_promise", "pricing"} <= categories

    def test_counts_match_claims(self, memory):
        ledger = memory["claim_ledger"]
        assert sum(ledger["counts_by_category"].values()) == len(ledger["claims"])


# ---------------------------------------------------------------------------
# Contradiction detection (NUM-857 done-when: fires on the fixture)
# ---------------------------------------------------------------------------

class TestContradictions:
    def test_exactly_the_planted_contradictions_fire(self, memory):
        assert len(memory["contradictions"]) == len(
            DEAL_MEMORY_FIXTURE.expected_contradictions
        )

    @pytest.mark.parametrize(
        "expected", DEAL_MEMORY_FIXTURE.expected_contradictions,
        ids=lambda e: e.kind,
    )
    def test_planted_contradiction_quoted_from_both_sides(self, memory, expected):
        match = next(
            (
                c for c in memory["contradictions"]
                if c["kind"] == expected.kind
                and c["earlier"]["call_index"] == expected.earlier_call_index
                and c["later"]["call_index"] == expected.later_call_index
            ),
            None,
        )
        assert match is not None, f"{expected.kind} did not fire"
        assert expected.earlier_quote_substring in match["earlier"]["quote"]
        assert expected.later_quote_substring in match["later"]["quote"]
        assert match["earlier"]["call_id"] != match["later"]["call_id"]

    def test_agreeing_calls_do_not_fire(self, memory):
        # Calls 1 and 2 both say Q3 — the chain must not flag that pair.
        for c in memory["contradictions"]:
            assert not (
                c["earlier"]["call_index"] == 1 and c["later"]["call_index"] == 2
            )

    def test_neutral_to_champion_is_not_a_stance_conflict(self, memory):
        assert all(
            c["kind"] != "stakeholder_stance_conflict"
            for c in memory["contradictions"]
        )


# ---------------------------------------------------------------------------
# What-changed diff
# ---------------------------------------------------------------------------

class TestWhatChanged:
    def test_one_diff_per_consecutive_pair(self, memory):
        diffs = memory["what_changed"]
        assert [(d["from_call_index"], d["to_call_index"]) for d in diffs] == [
            (1, 2), (2, 3), (3, 4),
        ]

    @pytest.mark.parametrize(
        "expected", DEAL_MEMORY_FIXTURE.expected_changes,
        ids=lambda e: f"c{e.to_call_index}-{e.change_type}",
    )
    def test_planted_change_fires_with_citation(self, memory, expected):
        diff = next(
            d for d in memory["what_changed"]
            if d["to_call_index"] == expected.to_call_index
        )
        match = next(
            (
                ch for ch in diff["changes"]
                if ch["change_type"] == expected.change_type
                and expected.quote_substring in ch["claim"]["quote"]
            ),
            None,
        )
        assert match is not None, (
            f"{expected.change_type} with quote ~'{expected.quote_substring}' "
            f"did not fire on call {expected.to_call_index}"
        )
        assert match["claim"]["claim_id"]

    def test_forbidden_changes_do_not_fire(self, memory):
        for to_idx, forbidden in DEAL_MEMORY_FIXTURE.forbidden_change_types_by_call.items():
            diff = next(
                d for d in memory["what_changed"] if d["to_call_index"] == to_idx
            )
            fired = {ch["change_type"] for ch in diff["changes"]}
            assert not (fired & set(forbidden)), (
                f"call {to_idx} fired forbidden change types: {fired & set(forbidden)}"
            )

    def test_changes_with_previous_cite_both_sides(self, memory):
        for diff in memory["what_changed"]:
            for ch in diff["changes"]:
                if "previous" in ch:
                    assert ch["previous"]["quote"].strip()
                    assert ch["previous"]["call_index"] < diff["to_call_index"]


# ---------------------------------------------------------------------------
# Promise ledger
# ---------------------------------------------------------------------------

class TestPromiseLedger:
    def test_every_planted_promise_tracked(self, memory):
        assert len(memory["promise_ledger"]) == len(
            DEAL_MEMORY_FIXTURE.expected_promises
        )

    @pytest.mark.parametrize(
        "expected", DEAL_MEMORY_FIXTURE.expected_promises,
        ids=lambda e: e.status,
    )
    def test_promise_status(self, memory, expected):
        promise = next(
            (
                p for p in memory["promise_ledger"]
                if expected.quote_substring in p["quote"]
            ),
            None,
        )
        assert promise is not None
        assert promise["call_index"] == expected.promise_call_index
        assert promise["status"] == expected.status
        if expected.status == "addressed":
            assert promise["evidence"], "addressed promise needs cited evidence"
            evidence = promise["evidence"][0]
            assert evidence["call_index"] == expected.evidence_call_index
            assert evidence["quote"].strip()
            assert evidence["matched_tokens"]
        else:
            assert promise["evidence"] == []


# ---------------------------------------------------------------------------
# Prep brief — must render from ledger data only
# ---------------------------------------------------------------------------

class TestPrepBrief:
    def test_brief_sections_reference_ledger_entries(self, memory):
        brief = build_prep_brief(memory)
        s = brief["sections"]
        # Current state reflects the LATEST grounded claims.
        assert "30.000 Euro" in s["current_state"]["budget"]["quote"]
        timeline_topics = {t["topic"] for t in s["current_state"]["timelines"]}
        assert "decision" in timeline_topics
        stakeholders = {e["stakeholder"]: e["stance"] for e in s["current_state"]["stakeholders"]}
        assert stakeholders.get("frau weber") == "champion"
        assert stakeholders.get("herr brandt") == "blocker"
        assert [c["competitor"] for c in s["current_state"]["competitors"]] == ["gong"]
        assert len(s["open_contradictions"]) == 2
        assert len(s["unkept_promises"]) == 1
        assert "DSGVO" in s["unkept_promises"][0]["quote"]
        assert len(s["open_promises"]) == 1

    def test_every_quote_in_markdown_comes_from_the_ledger(self, memory):
        """No ungrounded generation: each quoted span in the rendered brief
        must be a verbatim ledger quote (claim or promise)."""
        brief = build_prep_brief(memory)
        markdown = render_prep_brief_markdown(brief)
        ledger_quotes = {c["quote"] for c in memory["claim_ledger"]["claims"]}
        ledger_quotes |= {p["quote"] for p in memory["promise_ledger"]}
        quoted_spans = re.findall(r'"([^"]+)"', markdown)
        assert quoted_spans, "brief should quote its evidence"
        for span in quoted_spans:
            assert span in ledger_quotes, f"ungrounded quote in brief: {span!r}"

    def test_markdown_contains_core_sections(self, memory):
        markdown = render_prep_brief_markdown(build_prep_brief(memory))
        assert "## Aktueller Stand" in markdown
        assert "## Widersprüche klären" in markdown
        assert "## Offene Zusagen" in markdown
        assert "—" not in markdown, "no em-dashes in user-facing copy"


# ---------------------------------------------------------------------------
# Memory document
# ---------------------------------------------------------------------------

class TestMemoryDocument:
    def test_document_shape(self, memory):
        assert memory["version"] == 1
        assert memory["call_count"] == 4
        assert memory["built_from_call_ids"] == [
            c.call_id for c in DEAL_MEMORY_FIXTURE.calls
        ]

    def test_deterministic_rebuild(self):
        assert build_deal_memory(_fixture_calls()) == build_deal_memory(_fixture_calls())

    def test_single_call_deal_has_no_cross_call_artifacts(self):
        memory = build_deal_memory(_fixture_calls()[:1])
        assert memory["contradictions"] == []
        assert memory["what_changed"] == []
        # The call-1 promise has no later call to check against yet.
        assert [p["status"] for p in memory["promise_ledger"]] == ["open"]

    def test_empty_deal(self):
        memory = build_deal_memory([])
        assert memory["claim_ledger"]["claims"] == []
        assert memory["contradictions"] == []
        assert memory["what_changed"] == []
        assert memory["promise_ledger"] == []
