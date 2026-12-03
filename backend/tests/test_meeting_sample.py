"""Tests for the onboarding-hero sample provisioner (NUM-1101).

The sample meeting is the first thing a non-technical first-timer sees, so two
things must not regress:

1. **The fixture is well-formed real output** — segments + a grounded summary
   in the exact shape the meeting-detail view renders (so the hero never shows
   a broken card).
2. **Provisioning is idempotent** — the sample id is a deterministic function
   of the workspace, so calling ``POST /meetings/sample`` on every page load
   creates the row once and never a second sample.

DB-free by design: it exercises the fixture + id derivation, which is where the
"real data, one per workspace" guarantees live.
"""

from __future__ import annotations

import uuid

from app.services.meeting_sample import (
    load_sample_fixture,
    sample_meeting_id,
)


def test_fixture_is_real_and_well_formed():
    fx = load_sample_fixture()

    # A clean, labelled NL sample so value lands before the first upload.
    assert fx["language"] == "nl"
    assert fx["title"]

    # Diarized transcript, neutral speaker labels (NUM-1064 contract).
    segments = fx["segments"]
    assert isinstance(segments, list) and len(segments) > 0
    for seg in segments:
        assert seg.get("text")
        assert str(seg.get("speaker", "")).startswith("Speaker")

    # Grounded summary in the summarize_meeting() shape the UI renders.
    summary = fx["summary"]
    assert isinstance(summary, dict)
    assert summary.get("summary")
    assert isinstance(summary.get("action_items"), list)
    assert isinstance(summary.get("decisions"), list)
    # The whole point of the sample is that value is visible immediately.
    assert len(summary["action_items"]) > 0

    # Every action item / decision keeps its verbatim quote (grounding, R2).
    for item in summary["action_items"] + summary["decisions"]:
        assert item.get("verbatim_quote")


def test_sample_id_is_deterministic_and_workspace_scoped():
    ws_a = uuid.uuid4()
    ws_b = uuid.uuid4()

    # Stable across calls -> idempotent provisioning (one sample per workspace).
    assert sample_meeting_id(ws_a) == sample_meeting_id(ws_a)
    # Distinct per workspace -> no cross-workspace collision.
    assert sample_meeting_id(ws_a) != sample_meeting_id(ws_b)
