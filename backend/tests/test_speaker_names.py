"""Unit tests for the manual speaker-naming overlay helpers (NUM-1275).

Pure functions (no DB) that sanitise user-typed names and apply the overlay to
the transcript + summary at read time. The endpoint contract is covered in
``test_meeting_speaker_naming.py``.
"""

from __future__ import annotations

from app.services import speaker_names as sn

SEGMENTS = [
    {"start": 0, "end": 1, "text": "hi", "speaker": "Speaker 1"},
    {"start": 1, "end": 2, "text": "yo", "speaker": "Speaker 2"},
    {"start": 2, "end": 3, "text": "ok", "speaker": "Speaker 1"},
    {"start": 3, "end": 4, "text": "...", "speaker": "unknown"},
]


def test_sanitize_name_trims_collapses_and_caps():
    assert sn.sanitize_name("  Ruben \n") == "Ruben"
    assert sn.sanitize_name("Maria   von  der   Heide") == "Maria von der Heide"
    # control chars (incl. newlines/tabs) become spaces then collapse
    assert sn.sanitize_name("a\x00b\tc") == "a b c"
    assert len(sn.sanitize_name("x" * 200)) == sn.MAX_NAME_LEN


def test_sanitize_name_empty_means_clear():
    assert sn.sanitize_name("") is None
    assert sn.sanitize_name("   ") is None
    assert sn.sanitize_name("\n\t") is None
    assert sn.sanitize_name(123) is None
    assert sn.sanitize_name(None) is None


def test_normalize_map_drops_unknown_labels_and_blanks():
    m = sn.normalize_map(
        {"Speaker 1": "Ruben", "Speaker 2": "", "Speaker 9": "Ghost", " ": "x"},
        allowed_labels={"Speaker 1", "Speaker 2", "unknown"},
    )
    # blank clears (dropped), unknown label dropped, empty key dropped
    assert m == {"Speaker 1": "Ruben"}


def test_normalize_map_without_allowlist_keeps_all_named():
    m = sn.normalize_map({"Speaker 1": "Ruben", "Speaker 2": "Maria"})
    assert m == {"Speaker 1": "Ruben", "Speaker 2": "Maria"}
    assert sn.normalize_map("not a dict") == {}


def test_roster_is_first_appearance_order_with_turns_and_names():
    r = sn.roster(SEGMENTS, {"Speaker 1": "Ruben"})
    assert r == [
        {"label": "Speaker 1", "name": "Ruben", "turns": 2},
        {"label": "Speaker 2", "name": None, "turns": 1},
        {"label": "unknown", "name": None, "turns": 1},
    ]


def test_apply_to_segments_is_non_destructive():
    out = sn.apply_to_segments(SEGMENTS, {"Speaker 1": "Ruben"})
    assert out[0]["speaker"] == "Ruben"
    assert out[1]["speaker"] == "Speaker 2"
    # input untouched
    assert SEGMENTS[0]["speaker"] == "Speaker 1"


def test_substitution_respects_label_boundaries():
    # replacing "Speaker 1" must never mangle "Speaker 12"
    names = {"Speaker 1": "Ruben", "Speaker 12": "Zoe"}
    txt = "Speaker 1 met Speaker 12 and Speaker 1 left."
    assert sn._substitute_text(txt, names) == "Ruben met Zoe and Ruben left."


def test_apply_to_summary_maps_owner_and_prose_but_not_quotes():
    summary = {
        "summary": "Speaker 2 agreed with Speaker 1.",
        "key_topics": ["Speaker 1 roadmap"],
        "action_items": [
            {
                "text": "do x",
                "owner_speaker": "Speaker 2",
                "verbatim_quote": "Speaker 2 said do x",
            }
        ],
        "decisions": [{"text": "ship", "verbatim_quote": "Speaker 1: ship"}],
    }
    out = sn.apply_to_summary(summary, {"Speaker 1": "Ruben", "Speaker 2": "Maria"})
    assert out["summary"] == "Maria agreed with Ruben."
    assert out["key_topics"] == ["Ruben roadmap"]
    assert out["action_items"][0]["owner_speaker"] == "Maria"
    # grounded verbatim quote MUST stay copied-from-transcript
    assert out["action_items"][0]["verbatim_quote"] == "Speaker 2 said do x"
    # input untouched
    assert summary["summary"] == "Speaker 2 agreed with Speaker 1."


def test_empty_overlay_is_passthrough():
    assert sn.apply_to_segments(SEGMENTS, None) is SEGMENTS
    assert sn.apply_to_segments(SEGMENTS, {}) is SEGMENTS
    summary = {"summary": "x"}
    assert sn.apply_to_summary(summary, {}) is summary
    assert sn.display_name("Speaker 1", None) == "Speaker 1"
