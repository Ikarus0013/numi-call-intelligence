"""German NLP layer unit tests (NUM-846).

Tests five pure sub-detectors from app.services.german_nlp:

1. Hedging detector — accuracy on the P0 Konjunktiv-II fixture set from NUM-842.
2. Separable-verb reunification — split and pre-joined forms.
3. Noun decompounding — compound noun splitting.
4. Modalpartikel-aware keyword counting — hedging context reduces weight.
5. Backchannel-aware metrics — interruption count differs from naive on a real fixture.

All tests are offline (no LLM, no network).

Hedging accuracy results are printed at the end of the test run so they can be
attached to the PR as required by the NUM-846 Done-when criteria.
"""

from __future__ import annotations

import pytest

from app.services.german_nlp.backchannel import (
    compute_backchannel_aware_metrics,
    interruption_count_backchannel_aware,
    is_backchannel,
)
from app.services.german_nlp.decompound import DecompoundResult, decompound, keyword_variants
from app.services.german_nlp.hedging import HedgeResult, detect_hedge
from app.services.german_nlp.keyword_counting import count_keyword_in_segments
from app.services.german_nlp.separable_verbs import SeparableVerbMatch, find_commitment_verbs
from app.services.coaching_v2.metrics import _interruptions  # naive baseline
from tests.fixtures.v3_hedging_set import ITEMS as HEDGING_ITEMS, HedgingItem


# ===========================================================================
# 1. Hedging detector — P0 Konjunktiv-II test set accuracy
# ===========================================================================


def _expected_is_hedged(item: HedgingItem) -> bool:
    return item.label == "hedged_noncommitment"


class TestHedgingDetectorAccuracy:
    """Accuracy of detect_hedge() on the full NUM-842 fixture set."""

    def _run_all(self) -> list[tuple[HedgingItem, HedgeResult, bool]]:
        results = []
        for item in HEDGING_ITEMS:
            result = detect_hedge(item.text)
            correct = result.is_hedged == _expected_is_hedged(item)
            results.append((item, result, correct))
        return results

    def test_konjunktiv_ii_subset_accuracy(self):
        """All Konjunktiv-II items (H26-H55) must be classified as hedged."""
        k2_items = [i for i in HEDGING_ITEMS if i.hedging_type == "konjunktiv_ii"]
        errors = []
        for item in k2_items:
            result = detect_hedge(item.text)
            if not result.is_hedged:
                errors.append(f"{item.item_id}: '{item.text}' → is_hedged=False")
        assert not errors, (
            f"NUM-846 P0: konjunktiv_ii items misclassified as genuine:\n"
            + "\n".join(errors)
        )

    def test_false_positive_subset_not_downgraded(self):
        """Polite-Konjunktiv false_positive items must NOT be classified as hedged."""
        fp_items = [i for i in HEDGING_ITEMS if i.hedging_type == "false_positive"]
        errors = []
        for item in fp_items:
            result = detect_hedge(item.text)
            if result.is_hedged:
                errors.append(f"{item.item_id}: '{item.text}' → wrongly hedged")
        assert not errors, (
            "NUM-846: polite-request items must not be downgraded:\n"
            + "\n".join(errors)
        )

    def test_double_hedge_subset_accuracy(self):
        """All double_hedge items must be classified as hedged."""
        dh_items = [i for i in HEDGING_ITEMS if i.hedging_type == "double_hedge"]
        errors = []
        for item in dh_items:
            result = detect_hedge(item.text)
            if not result.is_hedged:
                errors.append(f"{item.item_id}: '{item.text}' → not hedged")
        assert not errors, "\n".join(errors)

    def test_modalpartikel_subset_accuracy(self):
        """Modalpartikel items must be classified as hedged."""
        mp_items = [i for i in HEDGING_ITEMS if i.hedging_type == "modalpartikel"]
        errors = []
        for item in mp_items:
            result = detect_hedge(item.text)
            if not result.is_hedged:
                errors.append(f"{item.item_id}: '{item.text}' → not hedged")
        assert not errors, "\n".join(errors)

    def test_overall_accuracy_above_threshold(self):
        """Overall binary accuracy on the full NUM-842 set must be >= 90%."""
        results = self._run_all()
        correct = sum(1 for _, _, ok in results if ok)
        total = len(results)
        accuracy = correct / total
        # Print for PR attachment (Done-when: test-set results attached to PR)
        print(f"\n=== NUM-846 Hedging Detector Accuracy ===")
        print(f"Total items: {total}")
        print(f"Correct:     {correct}")
        print(f"Accuracy:    {accuracy:.1%}")
        wrong = [(item, res) for item, res, ok in results if not ok]
        if wrong:
            print(f"\nMisclassified ({len(wrong)}):")
            for item, res in wrong:
                exp = "hedged" if _expected_is_hedged(item) else "genuine"
                got = "hedged" if res.is_hedged else "genuine"
                print(f"  {item.item_id} [{item.hedging_type}]: expected={exp}, got={got}")
                print(f"    text: '{item.text}'")
        assert accuracy >= 0.90, (
            f"NUM-846: hedging detector accuracy {accuracy:.1%} < 90% threshold "
            f"({total - correct} / {total} misclassified)"
        )

    def test_genuine_items_not_hedged(self):
        """Items explicitly labeled genuine_commitment must not be hedged."""
        genuine_items = [
            i for i in HEDGING_ITEMS
            if i.label == "genuine_commitment"
            and i.hedging_type == "genuine"  # only unambiguously genuine
        ]
        errors = []
        for item in genuine_items:
            result = detect_hedge(item.text)
            if result.is_hedged:
                errors.append(f"{item.item_id}: '{item.text}'")
        assert not errors, (
            "genuine_commitment/genuine items wrongly classified as hedged:\n"
            + "\n".join(errors)
        )


# ===========================================================================
# 2. Hedging detector — unit tests for individual rules
# ===========================================================================


class TestDetectHedgeUnit:
    def test_plain_commitment_genuine(self):
        result = detect_hedge("Wir machen das.")
        assert result.is_hedged is False
        assert result.hedge_type == "genuine"

    def test_würde_hedge(self):
        result = detect_hedge("Wir würden uns das gerne nochmal überlegen.")
        assert result.is_hedged is True
        assert result.hedge_type == "konjunktiv_ii"
        assert result.k2_count >= 1

    def test_könnte_hedge(self):
        result = detect_hedge("Das könnte für uns interessant sein.")
        assert result.is_hedged is True

    def test_mal_particle_hedge(self):
        result = detect_hedge("Ich melde mich dann mal.")
        assert result.is_hedged is True
        assert result.hedge_type == "modalpartikel"

    def test_double_hedge_würde_mal(self):
        result = detect_hedge("Wir würden das mal prüfen wollen.")
        assert result.is_hedged is True
        assert result.hedge_type == "double_hedge"
        assert result.buying_signal_weight == 0.0

    def test_polite_könnten_sie_not_hedged(self):
        result = detect_hedge("Könnten Sie uns einen Proof of Concept vorstellen?")
        assert result.is_hedged is False
        assert result.hedge_type == "false_positive"

    def test_wäre_möglich_not_hedged(self):
        result = detect_hedge("Wäre es möglich, uns bis Freitag ein Angebot zu schicken?")
        assert result.is_hedged is False
        assert result.hedge_type == "false_positive"

    def test_würde_bitten_not_hedged(self):
        result = detect_hedge("Ich würde Sie bitten, das Angebot bis Montag zu schicken.")
        assert result.is_hedged is False
        assert result.hedge_type == "false_positive"

    def test_genuine_conditional_not_hedged(self):
        result = detect_hedge("Wenn wir uns auf den Preis einigen, unterschreiben wir sofort.")
        assert result.is_hedged is False
        assert result.hedge_type == "conditional"

    def test_k2_conditional_is_hedged(self):
        result = detect_hedge("Wir würden zustimmen, wenn die Konditionen stimmen.")
        assert result.is_hedged is True
        assert result.hedge_type == "konjunktiv_ii"

    def test_eigentlich_hedge(self):
        result = detect_hedge("Das klingt eigentlich interessant.")
        assert result.is_hedged is True

    def test_grundsätzlich_hedge(self):
        result = detect_hedge("Ich bin grundsätzlich dafür.")
        assert result.is_hedged is True

    def test_empty_string(self):
        result = detect_hedge("")
        assert result.is_hedged is False
        assert result.buying_signal_weight == 0.0

    def test_buying_signal_weight_genuine_is_positive(self):
        result = detect_hedge("Wir machen das.")
        assert result.buying_signal_weight > 0.0

    def test_buying_signal_weight_double_hedge_is_zero(self):
        result = detect_hedge("Ich könnte das ja mal intern ansprechen.")
        assert result.buying_signal_weight == 0.0

    def test_wäre_denkbar_not_hedged(self):
        result = detect_hedge("Wäre es denkbar, im Oktober zu starten?")
        assert result.is_hedged is False

    def test_conditional_sobald(self):
        result = detect_hedge("Sobald das Budget freigegeben ist, machen wir weiter.")
        assert result.is_hedged is False
        assert result.hedge_type == "conditional"


# ===========================================================================
# 3. Separable-verb reunification
# ===========================================================================


class TestSeparableVerbs:
    def test_sage_zu_recognized(self):
        matches = find_commitment_verbs("Ich sage zu.")
        infinitives = [m.infinitive for m in matches]
        assert "zusagen" in infinitives

    def test_sage_das_zu_recognized(self):
        matches = find_commitment_verbs("Ich sage das zu.")
        assert any(m.infinitive == "zusagen" for m in matches)

    def test_steigen_ein_recognized(self):
        matches = find_commitment_verbs("Wir steigen ein.")
        assert any(m.infinitive == "einsteigen" for m in matches)

    def test_machen_mit_recognized(self):
        matches = find_commitment_verbs("Ich mache mit.")
        assert any(m.infinitive == "mitmachen" for m in matches)

    def test_stimmen_zu_recognized(self):
        matches = find_commitment_verbs("Wir stimmen zu.")
        assert any(m.infinitive == "zustimmen" for m in matches)

    def test_zurückrufen_with_adverb(self):
        matches = find_commitment_verbs("Ich rufe morgen zurück.")
        assert any(m.infinitive == "zurückrufen" for m in matches)

    def test_weiterreichen_with_object(self):
        matches = find_commitment_verbs("Ich reiche das weiter.")
        assert any(m.infinitive == "weiterreichen" for m in matches)

    def test_prejoined_infinitive_recognized(self):
        matches = find_commitment_verbs("Ich würde da zusagen wollen.")
        assert any(m.infinitive == "zusagen" for m in matches)

    def test_split_form_flag(self):
        matches = find_commitment_verbs("Wir steigen ein.")
        match = next(m for m in matches if m.infinitive == "einsteigen")
        assert match.is_split_form is True

    def test_prejoined_flag(self):
        matches = find_commitment_verbs("Ich würde gerne mitmachen.")
        match = next(m for m in matches if m.infinitive == "mitmachen")
        assert match.is_split_form is False

    def test_no_false_positive_on_prefix_mismatch(self):
        # "ein" appears but not as einsteigen prefix
        matches = find_commitment_verbs("Das ist ein gutes Angebot.")
        # Should not match einsteigen — "ein" here is article, no matching stem
        assert not any(m.infinitive == "einsteigen" for m in matches)

    def test_unterschreiben_recognized(self):
        matches = find_commitment_verbs("Wir unterschreiben.")
        assert any(m.infinitive == "unterschreiben" for m in matches)

    def test_empty_text(self):
        assert find_commitment_verbs("") == []

    def test_generic_sentence_no_commitment_verb(self):
        matches = find_commitment_verbs("Das Wetter ist heute schön.")
        assert matches == []


# ===========================================================================
# 4. Noun decompounding
# ===========================================================================


class TestDecompound:
    def test_rahmenvertrag_split(self):
        result = decompound("Rahmenvertrag")
        assert len(result.parts) == 2
        assert "vertrag" in result.parts

    def test_verkaufsgespräch_split(self):
        result = decompound("Verkaufsgespräch")
        assert "gespräch" in result.parts

    def test_jahresumsatz_split(self):
        result = decompound("Jahresumsatz")
        assert "umsatz" in result.parts

    def test_budgetfreigabe_split(self):
        result = decompound("Budgetfreigabe")
        assert "freigabe" in result.parts

    def test_unknown_word_returns_self(self):
        result = decompound("Bliblabesel")
        assert result.parts == ["bliblabesel"]
        assert result.confidence == 0.0

    def test_confidence_zero_on_no_split(self):
        result = decompound("xyz")
        assert result.confidence == 0.0

    def test_empty_string(self):
        result = decompound("")
        assert result.parts == []

    def test_keyword_variants_includes_original(self):
        variants = keyword_variants("Rahmenvertrag")
        assert "rahmenvertrag" in variants

    def test_keyword_variants_includes_parts(self):
        variants = keyword_variants("Rahmenvertrag")
        assert "vertrag" in variants

    def test_known_vocab_word_confidence_1(self):
        result = decompound("vertrag")
        assert result.confidence == 1.0


# ===========================================================================
# 5. Modalpartikel-aware keyword counting
# ===========================================================================


class TestKeywordCounting:
    _SEGMENTS = [
        {
            "speaker": "prospect",
            "start": 0.0, "end": 5.0,
            "text": "Das Budget haben wir, wir machen weiter.",
        },
        {
            "speaker": "prospect",
            "start": 5.0, "end": 10.0,
            "text": "Wir müssten halt mal die Budgetfreigabe klären.",
        },
        {
            "speaker": "rep",
            "start": 10.0, "end": 15.0,
            "text": "Das Budget ist kein Problem.",
        },
    ]

    def test_raw_count(self):
        # "Budget" is a whole-word match. Segment 1 contains "Budget" as a
        # standalone token. Segment 2 contains "Budgetfreigabe" (compound) —
        # the tokenizer yields that as one token, so "Budget" does NOT match.
        result = count_keyword_in_segments(self._SEGMENTS, "Budget", speaker="prospect")
        assert result.raw_count == 1

    def test_raw_count_compound_keyword(self):
        # "Budgetfreigabe" as the keyword matches the compound token in segment 2.
        result = count_keyword_in_segments(
            self._SEGMENTS, "Budgetfreigabe", speaker="prospect"
        )
        assert result.raw_count == 1
        # Segment 2 is hedged ("müssten halt mal")
        assert result.hedged_count == 1
        assert result.genuine_count == 0

    def test_speaker_filter(self):
        result = count_keyword_in_segments(self._SEGMENTS, "Budget", speaker="rep")
        assert result.raw_count == 1

    def test_genuine_vs_hedged_split(self):
        result = count_keyword_in_segments(self._SEGMENTS, "Budget", speaker="prospect")
        # first segment: "Das Budget haben wir, wir machen weiter." → genuine
        # second segment: "Wir müssten halt mal die Budgetfreigabe klären." → hedged
        # NOTE: "Budget" appears in segment 1; "Budgetfreigabe" is a compound —
        # whole-word match only finds "Budget" in segment 1
        # "Budgetfreigabe" does not tokenize to "Budget" as separate word → raw=1
        # Let's test separately:
        assert result.genuine_count + result.hedged_count == result.raw_count

    def test_hedged_segment_has_lower_weight(self):
        genuine_result = count_keyword_in_segments(
            [{"speaker": "prospect", "start": 0.0, "end": 5.0,
              "text": "Wir kaufen das Produkt."}],
            "Produkt",
        )
        hedged_result = count_keyword_in_segments(
            [{"speaker": "prospect", "start": 0.0, "end": 5.0,
              "text": "Wir würden das Produkt eventuell prüfen."}],
            "Produkt",
        )
        assert hedged_result.effective_weight < genuine_result.effective_weight

    def test_zero_occurrences(self):
        result = count_keyword_in_segments(self._SEGMENTS, "Abschluss", speaker="prospect")
        assert result.raw_count == 0
        assert result.effective_weight == 0.0

    def test_case_insensitive_match(self):
        result = count_keyword_in_segments(
            [{"speaker": "prospect", "start": 0.0, "end": 5.0,
              "text": "Das BUDGET ist freigegeben."}],
            "budget",
        )
        assert result.raw_count == 1


# ===========================================================================
# 6. Backchannel detection
# ===========================================================================


class TestIsBackchannel:
    def test_ja_is_backchannel(self):
        assert is_backchannel({"text": "ja", "start": 3.5, "end": 4.0}) is True

    def test_genau_is_backchannel(self):
        assert is_backchannel({"text": "genau", "start": 5.0, "end": 5.5}) is True

    def test_mhm_is_backchannel(self):
        assert is_backchannel({"text": "mhm"}) is True

    def test_alles_klar_is_backchannel(self):
        assert is_backchannel({"text": "alles klar"}) is True

    def test_long_segment_not_backchannel(self):
        seg = {
            "text": "Das klingt sehr gut, wir würden das gerne evaluieren.",
            "start": 0.0, "end": 10.0,
        }
        assert is_backchannel(seg) is False

    def test_long_duration_not_backchannel(self):
        assert is_backchannel({"text": "ja", "start": 0.0, "end": 5.0}) is False

    def test_empty_text_not_backchannel(self):
        assert is_backchannel({"text": ""}) is False

    def test_natürlich_is_backchannel(self):
        assert is_backchannel({"text": "natürlich"}) is True

    def test_ja_genau_is_backchannel(self):
        assert is_backchannel({"text": "ja genau"}) is True


# ===========================================================================
# 7. Backchannel-aware metrics fixture: naive vs aware
# ===========================================================================


# A realistic German B2B call segment where the prospect inserts two
# backchannels while the rep is speaking. Naive counting wrongly records
# these as interruptions; backchannel-aware counting should return 0.
_BC_FIXTURE_SEGMENTS = [
    {
        "start": 0.0, "end": 12.0, "speaker": "rep",
        "text": "Ich erkläre Ihnen jetzt, wie das Analyse-Tool funktioniert.",
    },
    {
        "start": 4.0, "end": 4.5, "speaker": "prospect",
        "text": "ja",  # backchannel overlapping rep
    },
    {
        "start": 12.0, "end": 25.0, "speaker": "rep",
        "text": "Das System erkennt automatisch Kaufsignale im Gespräch.",
    },
    {
        "start": 16.0, "end": 16.5, "speaker": "prospect",
        "text": "genau",  # backchannel overlapping rep
    },
    {
        "start": 25.0, "end": 38.0, "speaker": "prospect",
        "text": "Das klingt gut. Wir würden das gerne evaluieren.",
    },
]


class TestBackchannelAwareMetrics:
    def test_naive_counts_backchannels_as_interruptions(self):
        naive = _interruptions(_BC_FIXTURE_SEGMENTS)
        assert naive == 2, (
            f"Naive _interruptions should count 2 (ja + genau overlap); got {naive}"
        )

    def test_aware_excludes_backchannels(self):
        aware = interruption_count_backchannel_aware(_BC_FIXTURE_SEGMENTS)
        assert aware == 0, (
            f"Backchannel-aware count should be 0; got {aware}"
        )

    def test_aware_differs_from_naive(self):
        naive = _interruptions(_BC_FIXTURE_SEGMENTS)
        aware = interruption_count_backchannel_aware(_BC_FIXTURE_SEGMENTS)
        assert aware != naive, (
            "NUM-846 Done-when: backchannel-aware count must differ from naive "
            "on this fixture"
        )

    def test_compute_backchannel_aware_metrics_interruption_override(self):
        metrics = compute_backchannel_aware_metrics(_BC_FIXTURE_SEGMENTS)
        assert metrics["interruption_count"] == 0

    def test_compute_backchannel_aware_metrics_backchannel_key(self):
        metrics = compute_backchannel_aware_metrics(_BC_FIXTURE_SEGMENTS)
        assert "backchannel_count" in metrics
        assert metrics["backchannel_count"]["prospect"] == 2
        assert metrics["backchannel_count"]["rep"] == 0

    def test_compute_backchannel_aware_metrics_schema_matches_base(self):
        """All keys from compute_metrics must be present."""
        from app.services.coaching_v2.metrics import compute_metrics
        base_keys = set(compute_metrics(_BC_FIXTURE_SEGMENTS).keys())
        aware_metrics = compute_backchannel_aware_metrics(_BC_FIXTURE_SEGMENTS)
        missing = base_keys - set(aware_metrics.keys())
        assert not missing, f"Keys missing from backchannel-aware metrics: {missing}"
