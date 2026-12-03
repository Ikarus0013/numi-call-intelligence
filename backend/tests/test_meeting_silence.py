"""Tests for the Whisper silence-hallucination guard (NUM-1157).

The guard is what stops a silent/dead-capture meeting (bot admitted but no audio
routed, or a tab shared without audio) from being summarised as if it were real.
It is pure and dependency-free, so these tests need no model, box, or DB.

Run:  python -m pytest tests/test_meeting_silence.py -q
"""

from __future__ import annotations

from app.services import meeting_silence as ms


def _segs(*texts: str) -> list[dict]:
    return [{"text": t} for t in texts]


# --- real speech is never flagged -------------------------------------------

def test_real_meeting_is_not_silent():
    v = ms.detect_no_speech(
        _segs(
            "Okay so let's start with the Q3 numbers.",
            "We closed eleven deals in the DACH region.",
            "Ruben wants the Dutch transcription benchmark by Friday.",
        ),
        duration_seconds=120.0,
    )
    assert v.is_silent is False
    assert v.reason == ""


def test_short_real_clip_is_not_flagged_as_sparse():
    # A legitimately short utterance under the density floor duration must pass.
    v = ms.detect_no_speech(_segs("Okay, ship it. Bye."), duration_seconds=6.0)
    assert v.is_silent is False


# --- the live incident: "Thank you." silence hallucination ------------------

def test_incident_thank_you_loop_is_flagged():
    v = ms.detect_no_speech(
        _segs("Thank you.", "Thank you.", "Thank you.", "Thank you."),
        duration_seconds=180.0,
    )
    assert v.is_silent is True
    assert v.reason == "hallucination"
    assert v.message == ms.NO_SPEECH_MESSAGE


def test_single_thank_you_is_flagged():
    v = ms.detect_no_speech(_segs("Thank you!"))
    assert v.is_silent is True
    assert v.reason == "hallucination"


def test_german_and_dutch_phantoms_are_flagged():
    assert ms.detect_no_speech(_segs("Vielen Dank fürs Zuschauen")).is_silent is True
    assert ms.detect_no_speech(_segs("Untertitel der Amara.org-Community")).is_silent is True
    assert ms.detect_no_speech(_segs("Bedankt voor het kijken")).is_silent is True
    assert ms.detect_no_speech(_segs("dank je wel")).is_silent is True


def test_youtube_outro_family_is_flagged():
    for phantom in ("Thanks for watching.", "Please subscribe.", "you", "Bye bye."):
        assert ms.detect_no_speech(_segs(phantom)).is_silent is True, phantom


def test_mixed_phantoms_are_flagged():
    # Whisper strings different phantoms together over one silent stretch. With
    # no duration signal the density tier can't help, so the all-phantom check
    # must catch them — whether they arrive as one segment or several.
    for segs in (
        _segs("Thank you. Bye."),
        _segs("Thank you.", "Bye."),
        _segs("Thank you. Thank you for watching."),
    ):
        v = ms.detect_no_speech(segs)  # duration_seconds omitted on purpose
        assert v.is_silent is True, segs
        assert v.reason == "hallucination"


def test_real_speech_with_a_closing_thanks_is_not_flagged():
    # A real meeting that merely ends on "thanks" must survive — only an
    # all-phantom transcript is silence.
    v = ms.detect_no_speech(
        _segs("Let's lock the sovereignty clause for Ruben. Thanks.")
    )
    assert v.is_silent is False


# --- empty / blank ----------------------------------------------------------

def test_empty_transcript_is_flagged():
    assert ms.detect_no_speech([]).reason == "empty"
    assert ms.detect_no_speech(_segs("", "   ", "\n")).reason == "empty"
    assert ms.detect_no_speech([{}]).reason == "empty"


# --- density tier -----------------------------------------------------------

def test_sparse_over_long_duration_is_flagged():
    # A handful of scattered real-ish words across a long recording reads as a
    # dead room, even if the words aren't in the known-phantom set.
    v = ms.detect_no_speech(_segs("um", "so", "yeah"), duration_seconds=600.0)
    assert v.is_silent is True
    assert v.reason == "sparse"


def test_sparse_without_duration_is_not_flagged():
    # No trustworthy duration -> density tier must not false-positive.
    v = ms.detect_no_speech(_segs("um", "so", "yeah"), duration_seconds=None)
    assert v.is_silent is False


def test_zero_duration_never_false_positives_dense_text():
    dense = _segs(" ".join(["word"] * 200))
    assert ms.detect_no_speech(dense, duration_seconds=0.0).is_silent is False


# --- normalisation edge cases -----------------------------------------------

def test_punctuation_and_whitespace_do_not_defeat_the_match():
    assert ms.detect_no_speech(_segs("  Thank   you...  ")).is_silent is True
    assert ms.detect_no_speech(_segs("thank you", "thank you")).reason == "hallucination"


# --- NUM-1184: per-segment artifact scrubbing --------------------------------
#
# The bya-gavt-oig shape: real speech interleaved with `***` runs (subtitle
# censor/music markers) and repeated "Ja." walls (DE/NL silence-loop). The
# meeting-level gate correctly does not fire; the scrubber cleans per segment.

def _texts(segs: list[dict]) -> list[str]:
    return [s["text"] for s in segs]


def test_scrub_drops_star_only_runs_keeps_real_speech():
    kept, dropped = ms.scrub_artifact_segments(
        _segs(
            "Goedemiddag allemaal.",
            "***",
            "***",
            "* * *",
            "We beginnen met de demo.",
        )
    )
    assert _texts(kept) == ["Goedemiddag allemaal.", "We beginnen met de demo."]
    assert dropped == 3


def test_scrub_collapses_ja_wall_to_single_segment():
    kept, dropped = ms.scrub_artifact_segments(
        _segs(
            "De video gaat nu spelen.",
            "Ja.", "Ja.", "Ja.", "Ja.", "Ja.", "Ja.",
            "Oké, dat was de eerste helft.",
        )
    )
    assert _texts(kept) == [
        "De video gaat nu spelen.",
        "Ja.",
        "Oké, dat was de eerste helft.",
    ]
    assert dropped == 5


def test_scrub_handles_stars_interleaved_with_phantom_run():
    # Star segments inside the run must not break run detection: pass 1 drops
    # them first, then the now-adjacent "Ja." copies collapse.
    kept, dropped = ms.scrub_artifact_segments(
        _segs("Echte zin één.", "Ja.", "***", "Ja.", "***", "Ja.", "Echte zin twee.")
    )
    assert _texts(kept) == ["Echte zin één.", "Ja.", "Echte zin twee."]
    assert dropped == 4


def test_scrub_preserves_isolated_legit_fillers():
    # A single "Ja." answer between distinct real segments is real speech.
    segs = _segs(
        "Kun je het scherm zien?",
        "Ja.",
        "Mooi, dan gaan we verder.",
        "Nee.",
        "Oké, dan wachten we even.",
    )
    kept, dropped = ms.scrub_artifact_segments(segs)
    assert _texts(kept) == _texts(segs)
    assert dropped == 0


def test_scrub_collapses_en_de_nl_phantom_repeats():
    # Known phantoms loop from the second copy (threshold 2) in all three sets.
    for phantom in ("Thank you.", "Vielen Dank.", "Bedankt voor het kijken."):
        kept, dropped = ms.scrub_artifact_segments(
            _segs("Real opening line here.", phantom, phantom, "Real closing line.")
        )
        assert _texts(kept) == [
            "Real opening line here.", phantom, "Real closing line.",
        ], phantom
        assert dropped == 1, phantom


def test_scrub_collapses_generic_loop_but_keeps_double():
    # Arbitrary (non-phantom) text: >=3 identical in a row is a Whisper loop...
    kept, _ = ms.scrub_artifact_segments(
        _segs("De demo werkt.", "De demo werkt.", "De demo werkt.")
    )
    assert _texts(kept) == ["De demo werkt."]
    # ...but an emphatic double is left alone.
    kept, dropped = ms.scrub_artifact_segments(
        _segs("Precies, precies.", "Precies, precies.")
    )
    assert len(kept) == 2
    assert dropped == 0


def test_scrub_real_transcript_untouched():
    segs = _segs(
        "Okay so let's start with the Q3 numbers.",
        "We closed eleven deals in the DACH region.",
        "Ruben wants the Dutch transcription benchmark by Friday.",
    )
    kept, dropped = ms.scrub_artifact_segments(segs)
    assert kept == segs
    assert dropped == 0


def test_scrub_empty_input():
    assert ms.scrub_artifact_segments([]) == ([], 0)


# --- NUM-1184: gate behavior unchanged / extended ----------------------------

def test_gate_still_fires_on_all_phantom_meetings():
    v = ms.detect_no_speech(
        _segs("Thank you.", "Thank you.", "Thank you."), duration_seconds=180.0
    )
    assert v.is_silent is True and v.reason == "hallucination"


def test_gate_fires_on_all_star_transcript_as_empty():
    # Stars normalise away entirely -> tier 1.
    assert ms.detect_no_speech(_segs("***", "* * *")).reason == "empty"


def test_gate_fires_on_pure_ja_wall():
    # Same family as "Thank you.": a whole-transcript Ja-loop is not a meeting.
    v = ms.detect_no_speech(_segs("Ja.", "Ja.", "Ja.", "Ja."))
    assert v.is_silent is True and v.reason == "hallucination"


def test_gate_does_not_fire_when_artifacts_interleave_real_speech():
    # The bya-gavt-oig shape end-to-end: gate passes, scrubber cleans.
    segs = _segs(
        "Welkom bij de meeting, we kijken naar de video.",
        "***", "Ja.", "Ja.", "Ja.", "***",
        "Dat was de Nederlandse video, tweede keer afspelen.",
        "Ja.", "Ja.", "Ja.",
        "Goed, tot volgende week.",
    )
    assert ms.detect_no_speech(segs, duration_seconds=300.0).is_silent is False
    kept, _ = ms.scrub_artifact_segments(segs)
    assert _texts(kept) == [
        "Welkom bij de meeting, we kijken naar de video.",
        "Ja.",
        "Dat was de Nederlandse video, tweede keer afspelen.",
        "Ja.",
        "Goed, tot volgende week.",
    ]
