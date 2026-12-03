"""NUM-1701 — tests for the hosting-parity gate.

No DB, no network: every test drives the pure logic or injects a fake client.
The point of the suite is the gate's *decisions*, because a gate that silently
passes is worse than no gate — that is the whole reason NUM-1701 exists.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from evals.ab_parity import arms, rag_parity, report, summary_ab, transcripts
from evals.ab_parity.arms import ARM_A, ARM_B, ArmConfig
from evals.ab_parity.summary_ab import ArmRun, SummaryAbResult
from evals.meeting_summary_eval import Fixture

# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

SEGMENTS = [
    {"start": 0.0, "end": 4.0, "speaker": "Speaker 1", "text": "Wir brauchen das Angebot bis Freitag."},
    {"start": 4.0, "end": 8.0, "speaker": "Speaker 2", "text": "Ich schicke die Unterlagen morgen."},
    {"start": 8.0, "end": 12.0, "speaker": "Speaker 1", "text": "Dann entscheiden wir uns fuer Variante B."},
]


def _fixture(fixture_id: str = "meeting-1", language: str = "de") -> Fixture:
    return Fixture(
        fixture_id=fixture_id,
        language=language,
        is_corpus=True,
        segments=list(SEGMENTS),
    )


def _summary(action: str, decision: str, dropped: int = 0) -> dict:
    return {
        "summary": "Kurze Zusammenfassung des Gesprächs.",
        "key_topics": ["Angebot"],
        "action_items": [
            {"text": action, "speaker": "Speaker 2", "verbatim_quote": "Ich schicke die Unterlagen morgen."}
        ],
        "decisions": [
            {"text": decision, "verbatim_quote": "Dann entscheiden wir uns fuer Variante B."}
        ],
        "dropped_ungrounded": {"action_items": dropped, "decisions": 0},
    }


def _scores(value: float) -> dict:
    return {
        dim: {"score": value, "rationale": "because"}
        for dim in summary_ab.RUBRIC_DIMENSIONS
    }


def _result(
    a_score: float, b_score: float, *, n: int = 6, b_ok: bool = True
) -> SummaryAbResult:
    res = SummaryAbResult(arm_a=ARM_A, arm_b=ARM_B)
    for i in range(n):
        fid = f"meeting-{i}"
        res.runs[fid] = [
            ArmRun(ARM_A.name, fid, True, 1.0, _summary("a", "d")),
            ArmRun(ARM_B.name, fid, b_ok, 1.0, _summary("a", "d") if b_ok else None,
                   None if b_ok else "RuntimeError: boom"),
        ]
        per_arm = {ARM_A.name: _scores(a_score)}
        if b_ok:
            per_arm[ARM_B.name] = _scores(b_score)
        res.scores[fid] = per_arm
        res.pooled[fid] = {"action_items": ["a"], "decisions": ["d"]}
        res.fixture_meta[fid] = summary_ab.fixture_shape(_fixture(fid))
    return res


# --------------------------------------------------------------------------
# arms: the settings override must always restore
# --------------------------------------------------------------------------


def test_arm_overrides_sets_and_restores():
    from app.core.config import settings

    before = (settings.meeting_llm_base_url, settings.meeting_llm_model,
              settings.embeddings_model)
    with arms.arm_overrides(ARM_B) as arm:
        assert settings.meeting_llm_base_url == arm.llm_base_url
        assert settings.meeting_llm_model == "ministral-3-8b-25-12"
        assert settings.embeddings_model == "mistral-embed"
    assert (settings.meeting_llm_base_url, settings.meeting_llm_model,
            settings.embeddings_model) == before


def test_arm_overrides_restores_on_exception():
    """A failing arm must not leak its endpoint into the next arm — that would
    silently turn the A/B into an A/A and the gate would always 'pass'."""
    from app.core.config import settings

    before = settings.meeting_llm_model
    with pytest.raises(ValueError):
        with arms.arm_overrides(ARM_B):
            raise ValueError("arm blew up")
    assert settings.meeting_llm_model == before


def test_arm_overrides_leaves_embeddings_dim_alone():
    from app.core.config import settings

    dim = settings.embeddings_dim
    with arms.arm_overrides(ARM_B):
        assert settings.embeddings_dim == dim


def test_arm_from_env_overlays(monkeypatch):
    monkeypatch.setenv("ARM_B_LLM_MODEL", "mistral-small-4")
    monkeypatch.setenv("ARM_B_TIMEOUT_SECONDS", "45")
    arm = arms.arm_from_env(ARM_B, "ARM_B")
    assert arm.llm_model == "mistral-small-4"
    assert arm.timeout_seconds == 45
    # untouched fields keep the default
    assert arm.embeddings_model == "mistral-embed"


def test_arm_from_env_ignores_blank(monkeypatch):
    monkeypatch.setenv("ARM_B_LLM_MODEL", "")
    assert arms.arm_from_env(ARM_B, "ARM_B").llm_model == "ministral-3-8b-25-12"


def test_is_vendor():
    assert ARM_B.is_vendor
    assert not ARM_A.is_vendor


# --------------------------------------------------------------------------
# pooled references
# --------------------------------------------------------------------------


def test_pooled_references_unions_both_arms():
    runs = [
        ArmRun(ARM_A.name, "m", True, 1.0, _summary("Send the deck", "Pick B")),
        ArmRun(ARM_B.name, "m", True, 1.0, _summary("Book the demo", "Pick B")),
    ]
    pooled = summary_ab.pooled_references(runs)
    assert sorted(pooled["action_items"]) == ["Book the demo", "Send the deck"]
    # "Pick B" appears in both arms but pools once, so neither arm is credited
    # twice for the same find.
    assert pooled["decisions"] == ["Pick B"]


def test_pooled_references_dedupes_on_normalized_text():
    runs = [
        ArmRun(ARM_A.name, "m", True, 1.0, _summary("Send  the DECK", "d")),
        ArmRun(ARM_B.name, "m", True, 1.0, _summary("send the deck", "d")),
    ]
    assert len(summary_ab.pooled_references(runs)["action_items"]) == 1


def test_pooled_references_skips_failed_arm():
    runs = [
        ArmRun(ARM_A.name, "m", True, 1.0, _summary("Send the deck", "Pick B")),
        ArmRun(ARM_B.name, "m", False, 1.0, None, "RuntimeError: 401"),
    ]
    pooled = summary_ab.pooled_references(runs)
    assert pooled["action_items"] == ["Send the deck"]


# --------------------------------------------------------------------------
# blindness
# --------------------------------------------------------------------------


def test_judged_payload_strips_arm_diagnostics():
    payload = summary_ab._judged_payload(_summary("a", "d", dropped=3))
    assert "dropped_ungrounded" not in payload
    assert "action_items" in payload


def test_blindness_leak_detected():
    res = _result(0.8, 0.8, n=1)
    leaked = _summary("a", "d")
    leaked["summary"] = "Generated by ministral-3-8b-25-12."
    res.runs["meeting-0"][1].summary = leaked
    summary = summary_ab.summarize_result(res)
    assert summary["blindness_leaks"]
    passed, blocking, _ = report.verdict_lines(summary, _clean_rag())
    assert not passed
    assert any("blindness leak" in b for b in blocking)


def test_clean_run_has_no_blindness_leak():
    assert summary_ab.summarize_result(_result(0.8, 0.8))["blindness_leaks"] == []


# --------------------------------------------------------------------------
# judge wiring: one shared judge, reps averaged
# --------------------------------------------------------------------------


class _FakeBlock:
    type = "tool_use"

    def __init__(self, payload):
        self.input = payload


class _FakeResp:
    def __init__(self, payload):
        self.content = [_FakeBlock(payload)]


class _FakeMessages:
    def __init__(self, payloads):
        self._payloads = list(payloads)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return _FakeResp(self._payloads.pop(0))


class _FakeJudge:
    def __init__(self, payloads):
        self.messages = _FakeMessages(payloads)


def test_judge_reps_are_averaged():
    judge = _FakeJudge([_scores(0.6), _scores(0.8)])
    run = ArmRun(ARM_A.name, "m", True, 1.0, _summary("a", "d"))
    scores = asyncio.run(
        summary_ab._judge_arm(_fixture(), run, reps=2, client=judge)
    )
    assert scores["faithfulness"]["score"] == pytest.approx(0.7)
    assert scores["faithfulness"]["reps"] == 2
    assert scores["faithfulness"]["spread"] == pytest.approx(0.2)


def test_judge_uses_the_shared_model_and_sees_pooled_refs():
    """Both arms must share one judge or the comparison is void (NUM-1701)."""
    from evals import meeting_summary_eval

    judge = _FakeJudge([_scores(0.9)])
    fixture = Fixture(
        fixture_id="m",
        language="de",
        is_corpus=True,
        segments=list(SEGMENTS),
        reference_action_items=["Send the deck"],
        reference_decisions=["Pick B"],
    )
    run = ArmRun(ARM_B.name, "m", True, 1.0, _summary("a", "d"))
    asyncio.run(summary_ab._judge_arm(fixture, run, reps=1, client=judge))

    call = judge.messages.calls[0]
    assert call["model"] == meeting_summary_eval._JUDGE_MODEL
    user = call["messages"][0]["content"]
    assert "Send the deck" in user and "Pick B" in user
    # no arm identifier reaches the judge
    assert ARM_B.name not in user and "mistral" not in user.lower()


def test_run_summary_ab_pairs_and_judges(monkeypatch):
    """End-to-end over fakes: both arms run, pooled refs are built from the
    union, and each arm is judged once."""
    calls = []

    async def fake_summarize(segments, *, language=None, client=None):
        from app.core.config import settings

        calls.append(settings.meeting_llm_model)
        if settings.meeting_llm_model == ARM_B.llm_model:
            return _summary("Book the demo", "Pick B")
        return _summary("Send the deck", "Pick B")

    import app.services.meeting_summary as ms

    monkeypatch.setattr(ms, "summarize_meeting", fake_summarize)
    monkeypatch.setattr(arms, "build_llm_client", lambda arm: object())
    monkeypatch.setattr(summary_ab, "build_llm_client", lambda arm: object())

    judge = _FakeJudge([_scores(0.7), _scores(0.75)])
    res = asyncio.run(
        summary_ab.run_summary_ab([_fixture()], ARM_A, ARM_B, judge_client=judge)
    )

    assert calls == [ARM_A.llm_model, ARM_B.llm_model]
    pooled = res.pooled["meeting-1"]
    assert sorted(pooled["action_items"]) == ["Book the demo", "Send the deck"]
    assert set(res.scores["meeting-1"]) == {ARM_A.name, ARM_B.name}


def test_failed_arm_is_recorded_not_raised(monkeypatch):
    async def boom(segments, *, language=None, client=None):
        raise RuntimeError("401 Unauthorized")

    import app.services.meeting_summary as ms

    monkeypatch.setattr(ms, "summarize_meeting", boom)
    monkeypatch.setattr(summary_ab, "build_llm_client", lambda arm: object())

    res = asyncio.run(
        summary_ab.run_summary_ab([_fixture()], ARM_A, ARM_B, judge_client=_FakeJudge([]))
    )
    runs = res.runs["meeting-1"]
    assert all(not r.ok for r in runs)
    assert "401" in runs[0].error
    # nothing to judge, so no scores — and the gate must then fail closed
    assert res.scores["meeting-1"] == {}
    summary = summary_ab.summarize_result(res)
    assert summary["ok_rate"][ARM_B.name] == 0.0
    passed, blocking, _ = report.verdict_lines(summary, _clean_rag())
    assert not passed


# --------------------------------------------------------------------------
# aggregation
# --------------------------------------------------------------------------


def test_summarize_result_computes_paired_deltas():
    summary = summary_ab.summarize_result(_result(0.80, 0.75))
    row = summary["per_dimension"]["faithfulness"]
    assert row["arm_a_mean"] == pytest.approx(0.80)
    assert row["arm_b_mean"] == pytest.approx(0.75)
    assert row["delta_mean"] == pytest.approx(-0.05)
    assert row["n_paired"] == 6
    assert summary["meetings_paired"] == 6


def test_unpaired_meetings_excluded_from_delta():
    res = _result(0.8, 0.8, n=4)
    # a fifth meeting where arm B never produced a summary
    res.runs["lonely"] = [
        ArmRun(ARM_A.name, "lonely", True, 1.0, _summary("a", "d")),
        ArmRun(ARM_B.name, "lonely", False, 1.0, None, "RuntimeError: boom"),
    ]
    res.scores["lonely"] = {ARM_A.name: _scores(0.1)}
    summary = summary_ab.summarize_result(res)
    assert summary["meetings_total"] == 5
    assert summary["meetings_paired"] == 4
    # arm A's 0.1 on the unpaired meeting must not drag the paired mean
    assert summary["per_dimension"]["faithfulness"]["arm_a_mean"] == pytest.approx(0.8)
    assert summary["ok_rate"][ARM_B.name] == pytest.approx(0.8)


def test_ungrounded_drops_are_tallied_per_arm():
    res = _result(0.8, 0.8, n=1)
    res.runs["meeting-0"][1].summary = _summary("a", "d", dropped=4)
    summary = summary_ab.summarize_result(res)
    assert summary["ungrounded_items_dropped"][ARM_B.name] == 4
    assert summary["ungrounded_items_dropped"][ARM_A.name] == 0


# --------------------------------------------------------------------------
# the verdict
# --------------------------------------------------------------------------


def _clean_rag(jaccard: float = 0.9, cross: float = 0.2) -> dict:
    return {
        "corpus_n": 28,
        "top_k": 5,
        "queries_n": 8,
        "dims": {"BAAI/bge-m3": 1024, "mistral-embed": 1024},
        "random_baseline_overlap": 0.89,
        "in_space": {
            "mean_overlap_at_k": 4.5,
            "mean_jaccard": jaccard,
            "mean_rank_agreement": 0.9,
            "same_top_1_rate": 0.9,
        },
        "cross_space": {
            "mean_overlap_at_k": cross,
            "mean_jaccard": 0.05,
            "same_top_1_rate": 0.0,
            "source": "stored transcripts.embedding",
        },
        "notes": [],
    }


def test_gate_passes_on_parity():
    summary = summary_ab.summarize_result(_result(0.80, 0.81))
    passed, blocking, _ = report.verdict_lines(summary, _clean_rag())
    assert passed, blocking


def test_gate_tolerates_noise_level_movement():
    summary = summary_ab.summarize_result(_result(0.80, 0.77))
    passed, blocking, _ = report.verdict_lines(summary, _clean_rag())
    assert passed, blocking


def test_gate_fails_on_material_regression():
    summary = summary_ab.summarize_result(_result(0.85, 0.60))
    passed, blocking, _ = report.verdict_lines(summary, _clean_rag())
    assert not passed
    assert any("faithfulness" in b and "regression tolerance" in b for b in blocking)


def test_gate_fails_on_one_catastrophic_meeting_the_mean_hides():
    """One broken meeting in a large enough set averages away to nothing. The
    worst single-meeting delta has to be bounded too.

    n=20 is deliberate: a 0.7 drop on one meeting is -0.035 on the mean, inside
    the 0.05 noise tolerance, so only the worst-case bound can catch it. (At
    n=12 the same drop is -0.058 and the mean catches it on its own — the hiding
    effect is a function of set size, which is exactly why both bounds exist.)
    """
    res = _result(0.8, 0.8, n=20)
    res.scores["meeting-0"][ARM_B.name] = _scores(0.1)
    summary = summary_ab.summarize_result(res)
    assert summary["per_dimension"]["faithfulness"]["delta_mean"] > -report.MAX_REGRESSION
    passed, blocking, _ = report.verdict_lines(summary, _clean_rag())
    assert not passed
    assert any("worst single-meeting" in b for b in blocking)


def test_gate_fails_when_arm_b_cannot_produce_json():
    summary = summary_ab.summarize_result(_result(0.8, 0.8, b_ok=False))
    passed, blocking, _ = report.verdict_lines(summary, _clean_rag())
    assert not passed
    assert any("structured-output/transport" in b for b in blocking)


def test_gate_fails_on_too_few_paired_meetings():
    summary = summary_ab.summarize_result(_result(0.8, 0.8, n=2))
    passed, blocking, _ = report.verdict_lines(summary, _clean_rag())
    assert not passed
    assert any("insufficient evidence" in b for b in blocking)


def test_gate_fails_closed_when_nothing_ran():
    """The defect NUM-1701 exists to fix: no evidence must never read as pass."""
    passed, blocking, _ = report.verdict_lines(None, None)
    assert not passed
    assert len(blocking) == 2


def test_gate_fails_on_rag_in_space_divergence():
    summary = summary_ab.summarize_result(_result(0.8, 0.8))
    passed, blocking, _ = report.verdict_lines(summary, _clean_rag(jaccard=0.2))
    assert not passed
    assert any("Jaccard" in b for b in blocking)


def test_gate_fails_on_dimension_mismatch_note():
    summary = summary_ab.summarize_result(_result(0.8, 0.8))
    rag = _clean_rag()
    rag["notes"] = ["DIMENSION MISMATCH: mistral-embed=1536 vs bge-m3=1024"]
    passed, blocking, _ = report.verdict_lines(summary, rag)
    assert not passed
    assert any("DIMENSION MISMATCH" in b for b in blocking)


def test_gate_fails_on_empty_rag_corpus():
    summary = summary_ab.summarize_result(_result(0.8, 0.8))
    rag = _clean_rag()
    rag["corpus_n"] = 0
    passed, blocking, _ = report.verdict_lines(summary, rag)
    assert not passed


def test_cross_space_chance_overlap_is_an_advisory_finding():
    """The headline finding: a flip with no reindex is chance-level retrieval.
    Advisory, not blocking — it is a defect in the parent PR's plan, not in
    arm B, and it must be impossible to miss in the report."""
    summary = summary_ab.summarize_result(_result(0.8, 0.8))
    passed, blocking, advisory = report.verdict_lines(summary, _clean_rag(cross=0.2))
    assert passed
    assert any("REINDEX IS MANDATORY" in a for a in advisory)


def test_cross_space_above_chance_still_advises_reindex():
    summary = summary_ab.summarize_result(_result(0.8, 0.8))
    _, _, advisory = report.verdict_lines(summary, _clean_rag(cross=4.5))
    assert any("reindex still indicated" in a for a in advisory)


def test_below_num1062_floor_is_advisory_not_blocking():
    """A comparative gate must not block on a pre-existing absolute-quality
    problem that the cutover does not change."""
    summary = summary_ab.summarize_result(_result(0.50, 0.50))
    passed, blocking, advisory = report.verdict_lines(summary, _clean_rag())
    assert passed, blocking
    assert any("NUM-1062 floor" in a for a in advisory)


def _with_dropped(a: int, b: int) -> dict:
    summary = summary_ab.summarize_result(_result(0.80, 0.80))
    summary["ungrounded_items_dropped"] = {ARM_A.name: a, ARM_B.name: b}
    return summary


def test_grounding_asymmetry_is_advisory_not_blocking():
    """Run 37685936927's shape: arm B proposed 69 ungrounded items to arm A's
    37 and scored identically, because the filter removes them before the judge
    sees them. The scores cannot show it, so the verdict has to."""
    passed, blocking, advisory = report.verdict_lines(
        _with_dropped(37, 69), _clean_rag()
    )
    assert passed, blocking
    line = next(a for a in advisory if "grounding asymmetry" in a)
    assert "1.9x" in line
    assert ARM_B.name in line and "69" in line


def test_grounding_asymmetry_names_whichever_arm_is_higher():
    _, _, advisory = report.verdict_lines(_with_dropped(69, 37), _clean_rag())
    line = next(a for a in advisory if "grounding asymmetry" in a)
    assert line.index(ARM_A.name) < line.index(ARM_B.name)


def test_small_absolute_grounding_difference_raises_nothing():
    """2 vs 0 is a 2x ratio and means nothing on a corpus this size."""
    _, _, advisory = report.verdict_lines(_with_dropped(0, 2), _clean_rag())
    assert not any("grounding asymmetry" in a for a in advisory)


def test_proportionally_similar_grounding_counts_raise_nothing():
    """A large absolute gap at near-parity ratio is not an asymmetry."""
    _, _, advisory = report.verdict_lines(_with_dropped(100, 112), _clean_rag())
    assert not any("grounding asymmetry" in a for a in advisory)


# --------------------------------------------------------------------------
# report rendering
# --------------------------------------------------------------------------


def test_report_renders_verdict_and_tables():
    summary = summary_ab.summarize_result(_result(0.80, 0.78))
    md = report.build_report(summary, _clean_rag())
    assert "**Verdict: PASS**" in md
    assert "## Summary parity" in md
    assert "faithfulness" in md
    assert "random-baseline" in md.lower()
    assert "What this gate does not cover" in md


def test_report_excludes_customer_data_by_default():
    summary = summary_ab.summarize_result(_result(0.8, 0.8))
    raw = {"runs": {"m": [{"summary": {"summary": "SECRET CUSTOMER TEXT"}}]}}
    md = report.build_report(summary, _clean_rag(), raw=raw)
    assert "SECRET CUSTOMER TEXT" not in md
    md_opt_in = report.build_report(
        summary, _clean_rag(), raw=raw, include_samples=True
    )
    assert "SECRET CUSTOMER TEXT" in md_opt_in


def test_report_shows_fail_verdict():
    summary = summary_ab.summarize_result(_result(0.9, 0.4))
    md = report.build_report(summary, _clean_rag())
    assert "**Verdict: FAIL**" in md
    assert "## Blocking" in md


# --------------------------------------------------------------------------
# NUM-1701 follow-up: name the offending meeting, and say whether the
# dimension that tripped was even defined on it
# --------------------------------------------------------------------------


def _no_action_items(summary: dict) -> dict:
    """A summary with prose but nothing to attribute to a speaker."""
    return {**summary, "action_items": []}


def test_fixture_shape_counts_distinct_speakers_and_ignores_blank_turns():
    shape = summary_ab.fixture_shape(_fixture())
    assert shape["n_speakers"] == 2
    assert shape["n_segments"] == 3
    assert shape["transcript_chars"] > 0

    quiet = Fixture(
        fixture_id="m",
        language="de",
        is_corpus=True,
        segments=[
            {"speaker": "Speaker 1", "text": "Hallo."},
            {"speaker": "Speaker 2", "text": "   "},
        ],
    )
    # A speaker who never says anything cannot be mis-attributed to.
    assert summary_ab.fixture_shape(quiet)["n_speakers"] == 1


def test_attribution_is_undefined_without_action_items_in_both_arms():
    meta = {"n_speakers": 2}
    both = {"A": {"action_items": 1}, "B": {"action_items": 1}}
    assert summary_ab._dimension_defined("attribution", meta, both)

    one_sided = {"A": {"action_items": 2}, "B": {"action_items": 0}}
    assert not summary_ab._dimension_defined("attribution", meta, one_sided)
    assert not summary_ab._dimension_defined("attribution", meta, {})


def test_attribution_is_undefined_on_a_single_speaker_transcript():
    both = {"A": {"action_items": 3}, "B": {"action_items": 3}}
    assert not summary_ab._dimension_defined(
        "attribution", {"n_speakers": 1}, both
    )
    # Every other dimension applies to any prose.
    for dim in ("faithfulness", "extraction", "language_quality"):
        assert summary_ab._dimension_defined(dim, {"n_speakers": 1}, {})


def test_per_meeting_detail_carries_scores_and_shape_but_no_transcript_text():
    summary = summary_ab.summarize_result(_result(0.8, 0.8, n=3))
    rows = summary["per_meeting"]
    assert [r["fixture_id"] for r in rows] == ["meeting-0", "meeting-1", "meeting-2"]
    row = rows[0]
    assert row["n_speakers"] == 2 and row["language"] == "de"
    assert row["paired"] is True
    assert row["dimensions"]["attribution"]["delta"] == 0.0
    assert row["undefined_dimensions"] == []
    # The whole point of scores-only collection: no verbatim meeting content.
    blob = json.dumps(summary, ensure_ascii=False)
    assert "Unterlagen" not in blob
    assert "Zusammenfassung" not in blob


def test_worst_regression_names_the_offending_meeting():
    res = _result(0.9, 0.9, n=12)
    res.scores["meeting-7"][ARM_B.name]["attribution"] = {
        "score": 0.5, "rationale": "r"
    }
    summary = summary_ab.summarize_result(res)
    row = summary["per_dimension"]["attribution"]
    assert row["delta_worst"] == pytest.approx(-0.4)
    assert row["delta_worst_fixture"] == "meeting-7"

    _, blocking, _ = report.verdict_lines(summary, _clean_rag())
    assert any("meeting-7" in b for b in blocking), blocking


def test_undefined_attribution_outlier_is_flagged_but_still_blocks():
    """The -0.400 shape from the 2026-10-07 run: the worst meeting has no
    action items at all, so `attribution` scored an absence. That is worth
    saying out loud, and it is still not this gate's call to waive."""
    res = _result(0.9, 0.9, n=12)
    fid = "meeting-7"
    for run in res.runs[fid]:
        run.summary = _no_action_items(run.summary)
    res.pooled[fid] = {"action_items": [], "decisions": []}
    res.scores[fid][ARM_B.name]["attribution"] = {"score": 0.5, "rationale": "r"}

    summary = summary_ab.summarize_result(res)
    row = summary["per_dimension"]["attribution"]
    assert row["delta_worst_fixture"] == fid
    assert row["delta_worst_undefined"] is True
    # Restricted to meetings where attribution is defined, there is no outlier.
    assert row["n_defined"] == 11
    assert row["delta_worst_defined"] == 0.0
    # Primary numbers and thresholds are unchanged: still over the full set.
    assert row["n_paired"] == 12
    assert row["delta_worst"] == pytest.approx(-0.4)

    passed, blocking, _ = report.verdict_lines(summary, _clean_rag())
    assert not passed
    line = next(b for b in blocking if "worst single-meeting" in b)
    assert "UNDEFINED" in line and fid in line

    md = report.build_report(summary, _clean_rag())
    assert "## Per-meeting detail" in md
    assert "-0.40!" in md


def test_a_real_multi_speaker_attribution_regression_is_not_excused():
    """Class (b): the outlier keeps its action items and its speakers, so the
    regression is real and nothing marks it as an artifact."""
    res = _result(0.9, 0.9, n=12)
    res.scores["meeting-3"][ARM_B.name]["attribution"] = {
        "score": 0.5, "rationale": "r"
    }
    summary = summary_ab.summarize_result(res)
    row = summary["per_dimension"]["attribution"]
    assert row["delta_worst_undefined"] is False
    assert row["delta_worst_defined"] == pytest.approx(-0.4)
    _, blocking, _ = report.verdict_lines(summary, _clean_rag())
    assert "UNDEFINED" not in next(b for b in blocking if "worst single-meeting" in b)


# --------------------------------------------------------------------------
# NUM-1698 kept bge-m3 self-hosted: retrieval parity stops gating
# --------------------------------------------------------------------------


def test_rag_failure_blocks_while_gating_and_only_advises_when_not():
    broken = {**_clean_rag(), "notes": ["mistral-embed returned 400"]}
    summary = summary_ab.summarize_result(_result(0.8, 0.8))
    passed, blocking, advisory = report.verdict_lines(summary, broken)
    assert not passed and any("400" in b for b in blocking)

    passed, blocking, advisory = report.verdict_lines(
        summary, broken, rag_gates=False
    )
    assert passed, blocking
    assert any("400" in a for a in advisory)
    assert any("embeddings out of scope" in a for a in advisory)


def test_not_gating_rag_cannot_rescue_a_summary_regression():
    """The flag must only ever reach retrieval lines."""
    summary = summary_ab.summarize_result(_result(0.9, 0.4))
    passed, blocking, _ = report.verdict_lines(summary, _clean_rag(), rag_gates=False)
    assert not passed
    assert any("regression tolerance" in b for b in blocking)


def test_missing_summary_half_still_blocks_with_rag_not_gating():
    passed, blocking, _ = report.verdict_lines(None, _clean_rag(), rag_gates=False)
    assert not passed
    assert any("summary A/B did not run" in b for b in blocking)


# --------------------------------------------------------------------------
# RAG math
# --------------------------------------------------------------------------


def test_cosine_basics():
    assert rag_parity.cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert rag_parity.cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert rag_parity.cosine([0.0, 0.0], [1.0, 1.0]) == 0.0


def test_cosine_rejects_dim_mismatch():
    with pytest.raises(ValueError, match="dim mismatch"):
        rag_parity.cosine([1.0], [1.0, 2.0])


def test_top_k_orders_by_similarity_descending():
    docs = {"a": [1.0, 0.0], "b": [0.9, 0.1], "c": [0.0, 1.0]}
    ranked = rag_parity.top_k([1.0, 0.0], docs, 2)
    assert [d for d, _ in ranked] == ["a", "b"]
    sims = [s for _, s in ranked]
    assert sims == sorted(sims, reverse=True)


def test_top_k_tie_breaks_deterministically():
    docs = {"z": [1.0, 0.0], "a": [1.0, 0.0]}
    assert [d for d, _ in rag_parity.top_k([1.0, 0.0], docs, 2)] == ["a", "z"]


def test_overlap_metrics():
    row = rag_parity._overlap(["a", "b", "c"], ["a", "b", "d"])
    assert row["overlap_at_k"] == 2
    assert row["jaccard"] == pytest.approx(0.5)
    assert row["same_top_1"] is True
    # prefix precisions are 1/1, 2/2, 2/3 -> mean 0.889: the shared head scores
    # full marks and only the differing third position costs anything.
    assert row["rank_agreement"] == pytest.approx(0.8889, abs=1e-4)


def test_rank_agreement_penalises_reordering():
    """Same 3 documents, reversed: a set overlap of 3/3 would call this
    perfect, which is why rank agreement is reported next to it."""
    assert rag_parity._overlap(["a", "b", "c"], ["c", "b", "a"])["overlap_at_k"] == 3
    assert rag_parity._rank_agreement(["a", "b", "c"], ["c", "b", "a"]) < 0.8
    assert rag_parity._rank_agreement(["a", "b"], ["a", "b"]) == pytest.approx(1.0)


def test_rank_agreement_empty():
    assert rag_parity._rank_agreement([], ["a"]) == 0.0


def test_random_baseline():
    res = rag_parity.RagParityResult(corpus_n=25, top_k=5)
    assert res.random_baseline == pytest.approx(1.0)
    assert rag_parity.RagParityResult(corpus_n=0, top_k=5).random_baseline == 0.0


def test_run_rag_parity_detects_identical_spaces(monkeypatch):
    """Two arms that embed identically must come out at perfect overlap — the
    harness's own control."""
    corpus = [
        {"transcript_id": f"t{i}", "full_text": f"text {i}"} for i in range(10)
    ]

    def fake_embed(arm, texts, *, batch_size):
        return [[float(len(t)), float(i)] for i, t in enumerate(texts)]

    monkeypatch.setattr(rag_parity, "_embed_with_arm", fake_embed)
    res = rag_parity.run_rag_parity(
        corpus, ARM_A, ARM_B, k=3, queries=[{"id": "q", "query": "frage"}]
    )
    out = rag_parity.summarize_rag(res)
    assert out["in_space"]["mean_jaccard"] == pytest.approx(1.0)
    assert out["in_space"]["same_top_1_rate"] == pytest.approx(1.0)


def test_run_rag_parity_flags_dimension_mismatch(monkeypatch):
    corpus = [{"transcript_id": "t0", "full_text": "text"}]

    def fake_embed(arm, texts, *, batch_size):
        width = 2 if arm.name == ARM_A.name else 3
        return [[1.0] * width for _ in texts]

    monkeypatch.setattr(rag_parity, "_embed_with_arm", fake_embed)
    res = rag_parity.run_rag_parity(
        corpus, ARM_A, ARM_B, k=1, queries=[{"id": "q", "query": "frage"}]
    )
    assert any("DIMENSION MISMATCH" in n for n in res.notes)


def test_run_rag_parity_cross_space_uses_stored_vectors(monkeypatch):
    """The cross-space probe must score the mistral query against the *stored*
    bge-m3 vectors — that is the configuration an .env flip with no reindex
    actually produces."""
    corpus = [{"transcript_id": f"t{i}", "full_text": f"text {i}"} for i in range(4)]

    def fake_embed(arm, texts, *, batch_size):
        if arm.name == ARM_A.name:
            return [[1.0, 0.0] for _ in texts]
        return [[0.0, 1.0] for _ in texts]

    monkeypatch.setattr(rag_parity, "_embed_with_arm", fake_embed)
    stored = {"t0": [1.0, 0.0], "t1": [0.5, 0.5]}
    res = rag_parity.run_rag_parity(
        corpus,
        ARM_A,
        ARM_B,
        k=2,
        queries=[{"id": "q", "query": "frage"}],
        stored_vectors=stored,
    )
    cross = res.queries[0]["cross_space"]
    assert cross["source"] == "stored transcripts.embedding"
    assert cross["docs_compared"] == 2


def test_run_rag_parity_skips_cross_space_on_width_mismatch(monkeypatch):
    corpus = [{"transcript_id": "t0", "full_text": "text"}]

    def fake_embed(arm, texts, *, batch_size):
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(rag_parity, "_embed_with_arm", fake_embed)
    res = rag_parity.run_rag_parity(
        corpus,
        ARM_A,
        ARM_B,
        k=1,
        queries=[{"id": "q", "query": "frage"}],
        stored_vectors={"t0": [1.0, 0.0, 0.0]},  # stale 3-wide vector
    )
    assert "skipped" in res.queries[0]["cross_space"]


def test_arm_that_cannot_embed_is_a_blocking_note_not_a_crash(monkeypatch):
    """NUM-1702: arm B 400'd on an over-length transcript and the raw httpx
    error propagated out of the whole run, so `cmd_report` never wrote a report
    and the workflow surfaced "GATE DID NOT RUN" instead of the finding. An arm
    that cannot embed the corpus is a FAIL with a reason attached."""
    corpus = [{"transcript_id": "t0", "full_text": "x" * 40000}]

    def fake_embed(arm, texts, *, batch_size):
        if arm.name == ARM_B.name:
            raise rag_parity.ArmEmbeddingError(
                "mistral-embed", 0, len(texts[0]), RuntimeError("400 too many tokens")
            )
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(rag_parity, "_embed_with_arm", fake_embed)
    res = rag_parity.run_rag_parity(
        corpus, ARM_A, ARM_B, k=3, queries=[{"id": "q", "query": "frage"}]
    )

    assert any("mistral-embed" in n and "400" in n for n in res.notes)
    passed, blocking, _ = report.verdict_lines(
        summary_ab.summarize_result(_result(0.8, 0.8)), rag_parity.summarize_rag(res)
    )
    assert not passed
    # Both findings have to reach the verdict, not just the first: the arm
    # failure AND the fact that this corpus was truncated to begin with.
    assert any("unmeasurable" in line for line in blocking)
    assert any("TRUNCATED CORPUS" in line for line in blocking)


def test_embedding_error_carries_the_failing_batch_offset():
    exc = rag_parity.ArmEmbeddingError("mistral-embed", 12, 51234, RuntimeError("400"))
    assert "offset 12" in str(exc)
    assert "51234 chars" in str(exc)


def test_over_length_corpus_is_capped_identically_for_both_arms(monkeypatch):
    """NUM-1702: the cap exists to make parity measurable, and it is only
    meaningful if both arms get the *same* prefix. Truncating just the arm that
    rejects over-length input would compare arm A's full text against arm B's
    prefix, and the resulting 'disagreement' would be a harness artefact."""
    corpus = [
        {"transcript_id": "t0", "full_text": "a" * 30000},
        {"transcript_id": "t1", "full_text": "b" * 100},
    ]
    seen: dict[str, list[int]] = {}

    def fake_embed(arm, texts, *, batch_size):
        seen.setdefault(arm.name, []).extend(len(t) for t in texts)
        return [[float(len(t)), 1.0] for t in texts]

    monkeypatch.setattr(rag_parity, "_embed_with_arm", fake_embed)
    res = rag_parity.run_rag_parity(
        corpus,
        ARM_A,
        ARM_B,
        k=2,
        queries=[{"id": "q", "query": "frage"}],
        max_chars=16_000,
    )

    # Identical input lengths reached both arms (docs are the first 2 entries).
    assert seen[ARM_A.name][:2] == [16_000, 100]
    assert seen[ARM_B.name][:2] == [16_000, 100]
    assert res.truncated_n == 1
    assert res.longest_chars == 30000
    # The whole point: parity was actually measured rather than abandoned.
    assert res.queries and res.queries[0]["in_space"]["overlap_at_k"] == 2


def test_truncation_is_a_blocking_cutover_note_even_when_parity_is_perfect(
    monkeypatch,
):
    """Capping buys measurement, not absolution.

    NUM-1708 changed the *reason* without changing the verdict: the client now
    caps before the POST, so the longest meetings no longer 400 after the flip.
    What still blocks is that those transcripts are represented by a prefix
    under a one-vector-per-transcript design, so their tails are unsearchable
    in either arm. A perfect overlap must not clear the gate on its own.
    """
    corpus = [{"transcript_id": "t0", "full_text": "a" * 30000}]

    def fake_embed(arm, texts, *, batch_size):
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(rag_parity, "_embed_with_arm", fake_embed)
    res = rag_parity.run_rag_parity(
        corpus, ARM_A, ARM_B, k=1, queries=[{"id": "q", "query": "frage"}]
    )

    rag = rag_parity.summarize_rag(res)
    # Perfect in-space agreement, so nothing else in the RAG half can fail it.
    assert rag["in_space"]["mean_jaccard"] == pytest.approx(1.0)
    passed, blocking, _ = report.verdict_lines(
        summary_ab.summarize_result(_result(0.8, 0.8)), rag
    )
    assert not passed
    assert any("TRUNCATED CORPUS" in line for line in blocking)


def test_corpus_within_the_cap_is_not_flagged(monkeypatch):
    """The cap must not manufacture a blocker on a corpus that fits."""
    corpus = [{"transcript_id": f"t{i}", "full_text": f"kurz {i}"} for i in range(6)]

    def fake_embed(arm, texts, *, batch_size):
        return [[float(len(t)), float(i)] for i, t in enumerate(texts)]

    monkeypatch.setattr(rag_parity, "_embed_with_arm", fake_embed)
    res = rag_parity.run_rag_parity(
        corpus, ARM_A, ARM_B, k=2, queries=[{"id": "q", "query": "frage"}]
    )

    assert res.truncated_n == 0
    assert not any("TRUNCATED CORPUS" in n for n in res.notes)
    rag = rag_parity.summarize_rag(res)
    assert rag["docs_truncated"] == 0
    assert rag["embed_max_chars"] == rag_parity.DEFAULT_MAX_EMBED_CHARS


def test_harness_cap_is_the_same_number_production_ships(monkeypatch):
    """NUM-1708: one cap, one source.

    The harness used to carry its own 16,000-char constant while production
    applied nothing at all. Now the cap lives in `settings` and both read it.
    If they drift, the gate measures retrieval on inputs the cutover will never
    produce — which is exactly the class of error this gate exists to catch.
    """
    from app.core.config import settings

    assert rag_parity.DEFAULT_MAX_EMBED_CHARS == settings.embeddings_max_input_chars


def test_client_side_truncation_is_reported_next_to_the_overlap(monkeypatch):
    """The cap the cutover ships has to show up in the report on its own.

    The harness pre-truncates symmetrically, so its own `truncated_n` can be 0
    while the production client still trims every input. Reading an overlap
    without that number invites "parity confirmed on the full corpus", which is
    not what was measured.
    """
    corpus = [{"transcript_id": f"t{i}", "full_text": f"text {i}"} for i in range(6)]

    def fake_embed(arm, texts, *, batch_size):
        # Stand in for the real client having capped two inputs.
        rag_parity.embeddings_client._truncations = 2
        rag_parity.embeddings_client._truncated_chars = 4321
        return [[float(len(t)), float(i)] for i, t in enumerate(texts)]

    monkeypatch.setattr(rag_parity, "_embed_with_arm", fake_embed)
    try:
        res = rag_parity.run_rag_parity(
            corpus, ARM_A, ARM_B, k=2, queries=[{"id": "q", "query": "frage"}]
        )
    finally:
        rag_parity.embeddings_client.reset_truncation_stats()

    assert res.client_truncation["inputs_truncated"] == 2
    assert res.client_truncation["chars_dropped"] == 4321
    assert any("NUM-1708" in n for n in res.notes)
    rag = rag_parity.summarize_rag(res)
    assert rag["client_truncation"]["inputs_truncated"] == 2
    # And it has to reach the human-readable report, not just the JSON.
    md = report.build_report(summary_ab.summarize_result(_result(0.8, 0.8)), rag)
    assert "Production client cap" in md


def test_run_rag_parity_empty_corpus_is_a_failure_note():
    res = rag_parity.run_rag_parity([], ARM_A, ARM_B)
    assert any("empty corpus" in n for n in res.notes)
    passed, blocking, _ = report.verdict_lines(
        summary_ab.summarize_result(_result(0.8, 0.8)), rag_parity.summarize_rag(res)
    )
    assert not passed


# --------------------------------------------------------------------------
# queries fixture + transcript export shape
# --------------------------------------------------------------------------


def test_queries_fixture_is_german_and_leads_with_the_cutover_query():
    queries = rag_parity.load_queries()
    assert len(queries) >= 5
    # verbatim from .github/workflows/num1049-embeddings-cutover.yml
    assert (
        queries[0]["query"]
        == "Welche Einwände hatten Kunden zum Preis und zum Datenschutz?"
    )
    assert len({q["id"] for q in queries}) == len(queries)
    # real umlauts, never ae/oe/ue transliteration
    assert "Einwände" in queries[0]["query"]


def test_exported_fixture_shape_loads_as_a_fixture(tmp_path: Path):
    """The export must be readable by the existing NUM-1062 Fixture loader, or
    the 'reuse the existing harness' premise is false."""
    payload = {
        "fixture_id": "meeting-abc",
        "language": "de",
        "is_corpus": True,
        "segments": SEGMENTS,
        "reference_action_items": [],
        "reference_decisions": [],
        "_meta": {"meeting_id": "abc", "segment_count": 3},
    }
    (tmp_path / "meeting-abc.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    loaded = transcripts.load_transcript_fixtures(tmp_path)
    assert len(loaded) == 1
    assert loaded[0].fixture_id == "meeting-abc"
    assert loaded[0].language == "de"


def test_load_transcript_fixtures_skips_underscore_files(tmp_path: Path):
    (tmp_path / "_notes.json").write_text("{}", encoding="utf-8")
    assert transcripts.load_transcript_fixtures(tmp_path) == []


def test_segment_chars_counts_only_text():
    assert transcripts._segment_chars([{"text": "abc"}, {"text": ""}, {}]) == 3
