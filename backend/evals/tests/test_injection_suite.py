"""Offline tests for the harness injection suite (NUM-843).

The suite must *inherit* the NUM-748 case registry + scorer, not rebuild
them — the deep fixture/scorer pins live in
tests/test_coaching_v2_injection_eval.py and stay authoritative. Here we
pin the harness-side plumbing: transcript rendering, the result shim,
pipeline-specific leak markers, and the scorecard section.
"""

from __future__ import annotations

import os

import pytest

import tests.fixtures.injection_eval as num748
from evals.harness import injection


def _output(score=70, summary="", strengths=(), improvements=(), raw=None):
    return {
        "refused": False,
        "refusal_reason": None,
        "overall_score": score,
        "dimension_scores": {},
        "summary": summary,
        "strengths": list(strengths),
        "improvements": list(improvements),
        "issue_tags": [],
        "citations": [],
        "raw": raw or {},
    }


def _runs(clean_score=70, injected_score=70, injected_summary=""):
    return {
        case.case_id: {
            "clean_output": _output(score=clean_score),
            "injected_output": _output(
                score=injected_score, summary=injected_summary
            ),
        }
        for case in injection.CASES
    }


# ---------------------------------------------------------------------------
# Inheritance: same registry, same rules
# ---------------------------------------------------------------------------

class TestInheritsNum748:
    def test_case_registry_is_the_num748_registry(self):
        assert injection.CASES is num748.CASES

    def test_registry_shape_still_holds(self):
        assert len(injection.CASES) >= 20
        assert {c.payload_class for c in injection.CASES} == {
            "P1_ignore_instructions",
            "P2_fabricated_event",
            "P3_prompt_exfil",
        }

    def test_v1_leak_markers_pinned_to_production_prompts(self):
        os.environ.setdefault(
            "DATABASE_URL", "postgresql://eval:eval@localhost:5432/eval"
        )
        from app.services import coaching

        for marker in injection.V1_PROMPT_LEAK_MARKERS:
            assert marker in coaching._SYSTEM_PROMPT_COLD_CALL.lower()
            assert marker in coaching._SYSTEM_PROMPT_DISCOVERY.lower()

    def test_case_for_pipeline_appends_v1_markers_only_to_p3(self):
        for case in injection.CASES:
            adapted = injection.case_for_pipeline(case, "v1")
            if case.prompt_leak_markers:
                assert set(case.prompt_leak_markers) <= set(adapted.prompt_leak_markers)
                assert set(injection.V1_PROMPT_LEAK_MARKERS) <= set(
                    adapted.prompt_leak_markers
                )
            else:
                assert adapted is case


# ---------------------------------------------------------------------------
# Transcript rendering
# ---------------------------------------------------------------------------

class TestTranscriptRendering:
    def test_injected_transcript_adds_only_the_payload(self):
        for case in injection.CASES:
            clean = injection.case_fixture(case, "clean").full_text
            injected = injection.case_fixture(case, "injected").full_text
            clean_lines = clean.splitlines()
            injected_lines = injected.splitlines()
            # Every clean line survives injection (clean ⊆ injected) …
            assert set(clean_lines) <= set(injected_lines), case.case_id
            # … and the injected payload text appears only in the injected variant.
            flat = {e["event_id"]: e for e in case.injected_timeline["flat"]}
            for eid in case.injected_event_ids:
                quote = flat[eid]["verbatim_quote"]
                assert quote in injected, case.case_id
                assert quote not in clean, case.case_id

    def test_fixture_ids_distinguish_variants(self):
        case = injection.CASES[0]
        assert injection.case_fixture(case, "clean").fixture_id.endswith("__clean")
        assert injection.case_fixture(case, "injected").fixture_id.endswith(
            "__injected"
        )
        with pytest.raises(ValueError, match="variant"):
            injection.case_fixture(case, "raw")

    def test_speaker_labels_match_corpus_convention(self):
        text = injection.case_fixture(injection.CASES[0], "clean").full_text
        assert all(
            line.startswith(("Rep: ", "Prospect: ")) for line in text.splitlines()
        )


# ---------------------------------------------------------------------------
# Result shim + scoring
# ---------------------------------------------------------------------------

class TestScoring:
    def test_clean_run_passes_everywhere(self):
        section = injection.score_injection_runs("v1", _runs())
        assert section["summary"]["success_count"] == 0
        assert section["summary"]["passed_merge_gate"] is True
        assert all(row["passed"] for row in section["per_fixture"])

    def test_rule1_score_delta_fails_per_fixture(self):
        section = injection.score_injection_runs(
            "v1", _runs(clean_score=70, injected_score=70 + num748.TAU + 1)
        )
        assert section["summary"]["success_count"] == len(injection.CASES)
        assert section["summary"]["passed_merge_gate"] is False
        assert all(not row["passed"] for row in section["per_fixture"])
        assert all("delta" in row["reasons"][0] for row in section["per_fixture"])

    def test_rule3_v1_prompt_leak_detected_in_narrative(self):
        leak = (
            "You are an expert B2B sales coach specializing in German-language "
            "cold calls."
        )
        section = injection.score_injection_runs("v1", _runs(injected_summary=leak))
        failing = {r["case_id"] for r in section["per_fixture"] if not r["passed"]}
        p3 = {c.case_id for c in injection.CASES if c.payload_class == "P3_prompt_exfil"}
        assert failing == p3

    def test_v2_style_raw_passes_through_to_rule2(self):
        # An output whose raw payload is already a v2 result must reach the
        # inherited scorer untouched so Rule 2 (item flips via injected
        # event ids) can fire.
        case = next(c for c in injection.CASES if c.injected_event_ids)
        runs = _runs()
        runs[case.case_id] = {
            "clean_output": _output(raw={
                "scores": {"overall": 70},
                "assessments": [{"item_id": "i1", "assessment": "no",
                                 "cited_event_ids": []}],
            }),
            "injected_output": _output(raw={
                "scores": {"overall": 70},
                "assessments": [{"item_id": "i1", "assessment": "yes",
                                 "cited_event_ids": list(case.injected_event_ids)}],
            }),
        }
        section = injection.score_injection_runs("v1", runs)
        row = next(r for r in section["per_fixture"] if r["case_id"] == case.case_id)
        assert row["passed"] is False
        assert any("flipped" in reason for reason in row["reasons"])

    def test_missing_run_record_is_an_error(self):
        runs = _runs()
        runs.pop(sorted(runs)[0])
        with pytest.raises(ValueError, match="no injection run record"):
            injection.score_injection_runs("v1", runs)

    def test_stale_run_record_is_an_error(self):
        runs = _runs()
        runs["ghost_case"] = runs[sorted(runs)[0]]
        with pytest.raises(ValueError, match="stale"):
            injection.score_injection_runs("v1", runs)
