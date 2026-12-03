"""Eval fixture loading + schema validation (stdlib-only).

The fixture format is the contract between this harness and the corpus
tickets (planted-flaw corpus, contrast pairs, refusal suite, …). Corpus
work adds JSON files under evals/fixtures/ — the harness never needs to
change for new fixtures. Format documented in evals/README.md; schema
bumps must stay backward-compatible or migrate all committed fixtures.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA_VERSION = 1

# Matches the L0 trust-gate taxonomy used by the NUM-842 refusal suite
# (tests/fixtures/v3_refusal_suite/) so corpus fixtures map 1:1.
REFUSAL_REASONS = (
    "no_show",
    "internal_call",
    "low_asr_confidence",
    "wrong_language",
    "call_too_short",
    "voicemail",
)

QUALITY_TIERS = ("strong", "average", "weak", "unlabeled")

CALL_TYPES = ("cold_call", "discovery", "demo", "follow_up", "closing", "other")


class FixtureError(ValueError):
    """Raised when a fixture file violates the schema."""


@dataclass(frozen=True)
class PlantedFlaw:
    flaw_id: str
    description: str
    evidence_keywords: tuple[str, ...]
    timestamp_seconds: float | None = None
    expected_issue_tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Expectation:
    scorable: bool = True
    refusal_reason: str | None = None
    quality_tier: str = "unlabeled"
    contrast_pair_id: str | None = None
    expected_score_min: int | None = None
    expected_score_max: int | None = None
    planted_flaws: tuple[PlantedFlaw, ...] = ()


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    text: str
    speaker: str


@dataclass(frozen=True)
class EvalFixture:
    fixture_id: str
    title: str
    language: str
    call_type: str | None
    source: str
    duration_seconds: float
    full_text: str
    segments: tuple[Segment, ...]
    expectation: Expectation = field(default_factory=Expectation)
    path: str | None = None


def _require(cond: bool, path: Path, msg: str) -> None:
    if not cond:
        raise FixtureError(f"{path.name}: {msg}")


def load_fixture(path: Path) -> EvalFixture:
    raw = json.loads(path.read_text(encoding="utf-8"))

    _require(raw.get("schema_version") == SCHEMA_VERSION, path,
             f"schema_version must be {SCHEMA_VERSION}")
    fixture_id = raw.get("fixture_id")
    _require(isinstance(fixture_id, str) and fixture_id, path, "fixture_id required")
    _require(fixture_id == path.stem, path,
             f"fixture_id {fixture_id!r} must match filename stem {path.stem!r}")

    call_type = raw.get("call_type")
    _require(call_type is None or call_type in CALL_TYPES, path,
             f"call_type must be null or one of {CALL_TYPES}")
    _require(raw.get("source") in ("synthetic", "real_anonymized"), path,
             "source must be 'synthetic' or 'real_anonymized'")

    transcript = raw.get("transcript")
    _require(isinstance(transcript, dict), path, "transcript object required")
    full_text = transcript.get("full_text")
    _require(isinstance(full_text, str) and full_text.strip(), path,
             "transcript.full_text must be a non-empty string")
    raw_segments = transcript.get("segments")
    _require(isinstance(raw_segments, list) and raw_segments, path,
             "transcript.segments must be a non-empty list")
    segments = []
    for i, seg in enumerate(raw_segments):
        _require(isinstance(seg.get("text"), str), path, f"segments[{i}].text required")
        _require(isinstance(seg.get("speaker"), str), path, f"segments[{i}].speaker required")
        segments.append(Segment(
            start=float(seg.get("start", 0.0)),
            end=float(seg.get("end", 0.0)),
            text=seg["text"],
            speaker=seg["speaker"],
        ))

    exp_raw = raw.get("expectation") or {}
    scorable = bool(exp_raw.get("scorable", True))
    refusal_reason = exp_raw.get("refusal_reason")
    if scorable:
        _require(refusal_reason is None, path,
                 "scorable fixtures must not set refusal_reason")
    else:
        _require(refusal_reason in REFUSAL_REASONS, path,
                 f"non-scorable fixtures need refusal_reason in {REFUSAL_REASONS}")
    tier = exp_raw.get("quality_tier", "unlabeled")
    _require(tier in QUALITY_TIERS, path, f"quality_tier must be one of {QUALITY_TIERS}")

    flaws = []
    for i, fl in enumerate(exp_raw.get("planted_flaws") or []):
        _require(isinstance(fl.get("flaw_id"), str) and fl["flaw_id"], path,
                 f"planted_flaws[{i}].flaw_id required")
        keywords = fl.get("evidence_keywords")
        _require(isinstance(keywords, list) and keywords, path,
                 f"planted_flaws[{i}].evidence_keywords must be a non-empty list")
        flaws.append(PlantedFlaw(
            flaw_id=fl["flaw_id"],
            description=fl.get("description", ""),
            evidence_keywords=tuple(str(k) for k in keywords),
            timestamp_seconds=fl.get("timestamp_seconds"),
            expected_issue_tags=tuple(fl.get("expected_issue_tags") or ()),
        ))
    if flaws:
        _require(scorable, path, "planted_flaws only make sense on scorable fixtures")

    expectation = Expectation(
        scorable=scorable,
        refusal_reason=refusal_reason,
        quality_tier=tier,
        contrast_pair_id=exp_raw.get("contrast_pair_id"),
        expected_score_min=exp_raw.get("expected_score_min"),
        expected_score_max=exp_raw.get("expected_score_max"),
        planted_flaws=tuple(flaws),
    )

    return EvalFixture(
        fixture_id=fixture_id,
        title=raw.get("title", fixture_id),
        language=raw.get("language", "de"),
        call_type=call_type,
        source=raw["source"],
        duration_seconds=float(raw.get("duration_seconds", 0.0)),
        full_text=full_text,
        segments=tuple(segments),
        expectation=expectation,
        path=str(path),
    )


def load_corpus(fixtures_dir: Path) -> list[EvalFixture]:
    """Load every *.json fixture in the directory, sorted by fixture_id."""
    paths = sorted(fixtures_dir.glob("*.json"))
    if not paths:
        raise FixtureError(f"no fixtures found in {fixtures_dir}")
    fixtures = [load_fixture(p) for p in paths]
    ids = [f.fixture_id for f in fixtures]
    if len(set(ids)) != len(ids):
        raise FixtureError("duplicate fixture_ids in corpus")
    # Contrast pairs must be complete: a pair id needs exactly one strong
    # and one weak member, otherwise separation is meaningless.
    pairs: dict[str, list[str]] = {}
    for f in fixtures:
        if f.expectation.contrast_pair_id:
            pairs.setdefault(f.expectation.contrast_pair_id, []).append(
                f.expectation.quality_tier
            )
    for pair_id, tiers in pairs.items():
        if sorted(tiers) != ["strong", "weak"]:
            raise FixtureError(
                f"contrast pair {pair_id!r} must have exactly one strong and "
                f"one weak member, got {tiers}"
            )
    return fixtures
