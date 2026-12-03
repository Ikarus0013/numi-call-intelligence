"""Offline tests for the V3 eval harness (NUM-840).

Everything here is deterministic: no LLM, no network, no DB. The CI gate
is two-fold — these tests, plus `python -m evals.run --pipeline v1
--mode replay --check` (committed runs must reproduce the committed
baseline scorecard byte-for-byte).
"""

from __future__ import annotations

import inspect
import json
import os
from pathlib import Path

import pytest

from evals.harness import scorecard as scorecard_mod
from evals.harness import scorers
from evals.harness.fixtures import FixtureError, load_corpus, load_fixture

EVALS_DIR = Path(__file__).resolve().parents[1]
FIXTURES_DIR = EVALS_DIR / "fixtures"
RUNS_V1_DIR = EVALS_DIR / "runs" / "v1"
INJECTION_RUNS_V1_DIR = EVALS_DIR / "runs" / "injection" / "v1"
BASELINE_V1 = EVALS_DIR / "baselines" / "v1_scorecard.json"


def _output(
    score=75,
    refused=False,
    strengths=(),
    improvements=(),
    issue_tags=(),
    summary="",
    citations=(),
):
    return {
        "refused": refused,
        "refusal_reason": "no_show" if refused else None,
        "overall_score": None if refused else score,
        "dimension_scores": {},
        "summary": summary,
        "strengths": list(strengths),
        "improvements": list(improvements),
        "issue_tags": list(issue_tags),
        "citations": list(citations),
        "raw": {},
    }


# ---------------------------------------------------------------------------
# Corpus integrity
# ---------------------------------------------------------------------------

class TestCorpus:
    def test_corpus_loads_and_validates(self):
        fixtures = load_corpus(FIXTURES_DIR)
        assert len(fixtures) >= 9

    def test_corpus_covers_every_scorecard_section(self):
        """The seed corpus must exercise refusals, planted flaws, and at
        least one contrast pair, or the V1 baseline measures nothing."""
        fixtures = load_corpus(FIXTURES_DIR)
        assert sum(1 for f in fixtures if not f.expectation.scorable) >= 2
        assert sum(len(f.expectation.planted_flaws) for f in fixtures) >= 3
        pair_ids = {
            f.expectation.contrast_pair_id
            for f in fixtures
            if f.expectation.contrast_pair_id
        }
        assert len(pair_ids) >= 1

    def test_rejects_refusal_fixture_without_reason(self, tmp_path):
        fixture = json.loads((FIXTURES_DIR / "refusal-noshow-01.json").read_text())
        fixture["expectation"]["refusal_reason"] = None
        bad = tmp_path / "refusal-noshow-01.json"
        bad.write_text(json.dumps(fixture))
        with pytest.raises(FixtureError, match="refusal_reason"):
            load_fixture(bad)

    def test_rejects_incomplete_contrast_pair(self, tmp_path):
        fixture = json.loads(
            (FIXTURES_DIR / "contrast-discovery-strong-01.json").read_text()
        )
        solo = tmp_path / "contrast-discovery-strong-01.json"
        solo.write_text(json.dumps(fixture))
        with pytest.raises(FixtureError, match="contrast pair"):
            load_corpus(tmp_path)


# ---------------------------------------------------------------------------
# V1 adapter is pinned to the production pipeline
# ---------------------------------------------------------------------------

class TestV1AdapterPinned:
    """If app/services/coaching.py changes its request, these fail and the
    adapter (plus the committed baseline) must be regenerated."""

    def _coaching_source(self):
        # Importing the app builds a SQLAlchemy engine from DATABASE_URL at
        # import time; a parseable dummy is enough (nothing connects here).
        os.environ.setdefault(
            "DATABASE_URL", "postgresql://eval:eval@localhost:5432/eval"
        )
        from app.services import coaching

        return inspect.getsource(coaching)

    def test_user_message_template_matches_production(self):
        from evals.harness.pipelines import V1_USER_TEMPLATE

        prefix = V1_USER_TEMPLATE.replace("\n", "\\n")
        assert prefix in self._coaching_source()

    def test_model_and_max_tokens_match_production(self):
        from app.core.config import settings
        from evals.harness.pipelines import V1_MAX_TOKENS, V1_MODEL

        src = self._coaching_source()
        # NUM-1046: production sources the model id from config through the
        # central llm_client wrapper, not a hardcoded literal. The pin still
        # holds — the eval adapter's V1_MODEL must equal the production
        # default so the committed baseline reflects the same model.
        assert "model=settings.llm_model_scoring" in src
        assert V1_MODEL == settings.llm_model_scoring
        assert f"max_tokens={V1_MAX_TOKENS}" in src


# ---------------------------------------------------------------------------
# Scorers
# ---------------------------------------------------------------------------

class TestScoreDistribution:
    def test_degenerate_all_same_band_detected(self):
        outputs = {f"f{i}": _output(score=s) for i, s in enumerate([80, 82, 84, 81, 83])}
        dist = scorers.score_distribution(outputs)
        assert dist["degenerate"] is True
        assert dist["degenerate_reasons"]

    def test_healthy_spread_not_degenerate(self):
        outputs = {f"f{i}": _output(score=s) for i, s in enumerate([25, 48, 62, 71, 88])}
        dist = scorers.score_distribution(outputs)
        assert dist["degenerate"] is False
        assert dist["degenerate_reasons"] == []

    def test_small_n_never_flags(self):
        outputs = {"a": _output(score=80), "b": _output(score=80)}
        assert scorers.score_distribution(outputs)["degenerate"] is False

    def test_refused_outputs_excluded(self):
        outputs = {"a": _output(score=70), "b": _output(refused=True)}
        assert scorers.score_distribution(outputs)["n_scored"] == 1


class TestPraiseJustificationAudit:
    TRANSCRIPT = (
        "Rep: Wie organisieren Sie heute die Schichtplanung für Ihre 240 "
        "Mitarbeiter in den drei Lagern?\nProspect: Größtenteils in Excel."
    )
    QUOTE = "Wie organisieren Sie heute die Schichtplanung für Ihre 240 Mitarbeiter"

    def _run(self, strengths=(), citations=(), summary=""):
        fixtures = {"f1": _fake_fixture("f1", self.TRANSCRIPT)}
        outputs = {
            "f1": _output(strengths=strengths, citations=citations, summary=summary)
        }
        return scorers.praise_justification(fixtures, outputs)

    def test_strength_traced_to_valid_citation_is_cited(self):
        result = self._run(
            strengths=[f'Starke Discovery-Frage: "{self.QUOTE}" zeigt Vorbereitung.'],
            citations=[{"kind": "strength", "quote": self.QUOTE,
                        "timestamp_seconds": 3.0}],
        )
        assert result["cited"] == 1
        assert result["unjustified"] == 0
        assert result["audit_passed"] is True

    def test_grounded_but_uncited_strength_fails_audit(self):
        result = self._run(
            strengths=[f'Starke Discovery-Frage: "{self.QUOTE}" zeigt Vorbereitung.'],
        )
        assert result["cited"] == 0
        assert result["grounded_uncited"] == 1
        assert result["unjustified"] == 1
        assert result["audit_passed"] is False

    def test_citation_quote_not_in_transcript_cannot_justify(self):
        result = self._run(
            strengths=['Hervorragende Frage: "Was ist Ihr Budget für 2027?"'],
            citations=[{"kind": "strength", "quote": "Was ist Ihr Budget für 2027?",
                        "timestamp_seconds": 3.0}],
        )
        assert result["cited"] == 0
        assert result["audit_passed"] is False

    def test_citation_must_match_the_statement(self):
        # Valid citation exists but shares nothing with the praise text.
        result = self._run(
            strengths=["Great rapport building and professional tone throughout."],
            citations=[{"kind": "strength", "quote": self.QUOTE,
                        "timestamp_seconds": 3.0}],
        )
        assert result["cited"] == 0
        assert result["unjustified"] == 1

    def test_summary_praise_is_audited(self):
        result = self._run(
            summary="Insgesamt eine hervorragende Gesprächsführung. Der Termin "
                    "endete ohne nächsten Schritt."
        )
        assert result["total_statements"] == 1
        assert result["unjustified"] == 1
        assert result["audit_passed"] is False

    def test_neutral_summary_yields_no_statements_and_null_audit(self):
        result = self._run(summary="Der Termin endete ohne nächsten Schritt.")
        assert result["total_statements"] == 0
        assert result["unjustified_rate"] is None
        assert result["audit_passed"] is None


class TestRefusalCorrectness:
    def test_v1_style_never_refusing_scores_zero_recall(self):
        fixtures = {
            "scorable": _fake_fixture("scorable", "text", scorable=True),
            "noshow": _fake_fixture("noshow", "text", scorable=False),
        }
        outputs = {"scorable": _output(), "noshow": _output(score=65)}
        result = scorers.refusal_correctness(fixtures, outputs)
        assert result["refusal_recall"] == 0.0
        assert result["false_refusal_rate"] == 0.0

    def test_correct_refusal_counted(self):
        fixtures = {"noshow": _fake_fixture("noshow", "text", scorable=False)}
        outputs = {"noshow": _output(refused=True)}
        assert scorers.refusal_correctness(fixtures, outputs)["refusal_recall"] == 1.0


class TestCitationValidity:
    def test_no_citations_yields_zero_coverage_null_validity(self):
        fixtures = {"f1": _fake_fixture("f1", "Rep: Guten Tag Frau Sommer.")}
        outputs = {"f1": _output(strengths=["a"], improvements=["b"])}
        result = scorers.citation_validity(fixtures, outputs)
        assert result["citations_total"] == 0
        assert result["validity_rate"] is None
        assert result["citation_coverage"] == 0.0

    def test_valid_and_invalid_citations_split(self):
        fixtures = {"f1": _fake_fixture("f1", "Rep: Guten Tag Frau Sommer.")}
        outputs = {
            "f1": _output(
                strengths=["a"],
                citations=[
                    {"kind": "strength", "quote": "Guten Tag Frau Sommer"},
                    {"kind": "strength", "quote": "this was never said"},
                ],
            )
        }
        result = scorers.citation_validity(fixtures, outputs)
        assert result["citations_valid"] == 1
        assert result["validity_rate"] == 0.5


class TestPlantedFlawRecall:
    def _fixtures(self):
        return {
            "weak": _fake_fixture(
                "weak",
                "text",
                flaws=[
                    {
                        "flaw_id": "ignored-budget",
                        "evidence_keywords": ["budget"],
                        "expected_issue_tags": ["objection_missed"],
                    }
                ],
            )
        }

    def test_caught_by_keyword(self):
        outputs = {
            "weak": _output(improvements=["Address the budget concern directly."])
        }
        result = scorers.planted_flaw_recall(self._fixtures(), outputs)
        assert result["recall"] == 1.0
        assert result["per_flaw"][0]["matched_by"] == "keyword"

    def test_caught_by_issue_tag(self):
        outputs = {"weak": _output(issue_tags=["objection_missed"])}
        result = scorers.planted_flaw_recall(self._fixtures(), outputs)
        assert result["per_flaw"][0]["matched_by"] == "issue_tag"

    def test_missed_flaw(self):
        outputs = {"weak": _output(improvements=["Talk slower."])}
        assert scorers.planted_flaw_recall(self._fixtures(), outputs)["recall"] == 0.0


class TestContrastPairsAndViolations:
    def test_separation_and_bounds(self):
        fixtures = {
            "strong": _fake_fixture(
                "strong", "t", tier="strong", pair="p1", score_min=60
            ),
            "weak": _fake_fixture("weak", "t", tier="weak", pair="p1", score_max=50),
        }
        outputs = {"strong": _output(score=78), "weak": _output(score=74)}
        pairs = scorers.contrast_pairs(fixtures, outputs)
        assert pairs["pairs"][0]["separation"] == 4
        violations = scorers.expectation_violations(fixtures, outputs)
        assert violations["count"] == 1
        assert violations["violations"][0]["kind"] == "score_above_max"


# ---------------------------------------------------------------------------
# Committed baseline reproducibility (the CI drift gate, also via CLI)
# ---------------------------------------------------------------------------

class TestCommittedBaseline:
    def test_replay_reproduces_committed_v1_baseline(self):
        fixtures = {f.fixture_id: f for f in load_corpus(FIXTURES_DIR)}
        outputs = {}
        for path in sorted(RUNS_V1_DIR.glob("*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            outputs[record["fixture_id"]] = record["output"]
        injection_runs = {}
        for path in sorted(INJECTION_RUNS_V1_DIR.glob("*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            injection_runs[record["case_id"]] = {
                "clean_output": record["clean_output"],
                "injected_output": record["injected_output"],
            }
        card = scorecard_mod.build_scorecard("v1", fixtures, outputs, injection_runs)
        assert scorecard_mod.to_json(card) == BASELINE_V1.read_text(encoding="utf-8")

    def test_missing_run_record_is_an_error(self):
        fixtures = {f.fixture_id: f for f in load_corpus(FIXTURES_DIR)}
        with pytest.raises(ValueError, match="no run record"):
            scorecard_mod.build_scorecard("v1", fixtures, {}, {})


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _fake_fixture(
    fid,
    full_text,
    scorable=True,
    flaws=None,
    tier="unlabeled",
    pair=None,
    score_min=None,
    score_max=None,
):
    from evals.harness.fixtures import (
        Expectation,
        EvalFixture,
        PlantedFlaw,
        Segment,
    )

    planted = tuple(
        PlantedFlaw(
            flaw_id=f["flaw_id"],
            description="",
            evidence_keywords=tuple(f["evidence_keywords"]),
            expected_issue_tags=tuple(f.get("expected_issue_tags", ())),
        )
        for f in (flaws or [])
    )
    return EvalFixture(
        fixture_id=fid,
        title=fid,
        language="de",
        call_type="discovery",
        source="synthetic",
        duration_seconds=60.0,
        full_text=full_text,
        segments=(Segment(0.0, 60.0, full_text, "rep"),),
        expectation=Expectation(
            scorable=scorable,
            refusal_reason=None if scorable else "no_show",
            quality_tier=tier,
            contrast_pair_id=pair,
            expected_score_min=score_min,
            expected_score_max=score_max,
            planted_flaws=planted,
        ),
    )
