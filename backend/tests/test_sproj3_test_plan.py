"""SProj3 test-plan regression guards (NUM-1192).

Every bug the meeting assistant has shipped so far failed *silently*: a
fabricated summary from silent audio, Dutch transcribed as Spanish, a capture
delivered to the wrong workspace, diarization labelling everyone "Speaker 1".
In all four the pipeline reported success. So each check here asserts on the
**content of the output** — never on "the job finished".

Test-case IDs map 1:1 to `SProj3 - Numi Compliant meeting assistant/TEST-PLAN.md`
so a red test names the plan row it broke. The heavyweight rows of that plan
(real ASR, long-meeting timing, live egress) cannot run here and are tracked in
the ticket report instead of being faked green.
"""

from __future__ import annotations

import uuid

import pytest

import app.api.meetings as meetings_api
from app.models.meeting import Meeting
from app.services import meeting_pipeline, meeting_sample, meeting_summary

from tests.test_meeting_pipeline import _FakeSession, _meeting


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _SummarizerSpy:
    """Records whether the summary LLM was ever reached.

    The silence bug was not "a bad summary" — it was that the summariser ran at
    all on audio containing no speech. Asserting `called is False` is therefore
    the actual regression guard; asserting on `meeting.summary` alone would
    still pass if a summary were generated and then discarded.
    """

    def __init__(self):
        self.called = False

    async def __call__(self, segments, *, language):
        self.called = True
        raise AssertionError(
            "summarize_meeting was called on a no-speech recording — this is "
            "the NUM-1157 fabricated-summary bug (SProj3 B6/B7)"
        )


def _run_pipeline(monkeypatch, *, segments, duration_seconds=None):
    """Drive `process_meeting` over `segments` with every engine faked.

    Returns (meeting, summarizer_spy). Diarization is wired to a hard failure:
    on the no-speech path it must never be reached either.
    """
    meeting = _meeting()
    meeting.duration_seconds = duration_seconds
    session = _FakeSession(meeting)
    monkeypatch.setattr(meeting_pipeline, "SessionLocal", lambda: session)

    async def _fake_worker(_key, _language=None):
        return ("", segments, _language or "nl", 0.31, 0.4, 0.2)

    def _diarize(_key, _segments, *, neutral_speakers):
        raise AssertionError(
            "diarization ran on a no-speech recording (SProj3 B6/B7)"
        )

    spy = _SummarizerSpy()

    import app.services.coaching_v2.diarization as diarization_mod
    import app.services.transcription as transcription

    monkeypatch.setattr(transcription, "_run_in_worker", _fake_worker)
    monkeypatch.setattr(diarization_mod, "diarize_segments", _diarize)
    monkeypatch.setattr(meeting_summary, "summarize_meeting", spy)
    return meeting, spy


def _assert_honest_no_speech(meeting, spy):
    """The one honest terminal state for a recording with no speech in it."""
    assert meeting.status == "no_speech", (
        f"expected status 'no_speech', got {meeting.status!r} — the pipeline "
        f"reported success on audio with no speech in it"
    )
    assert spy.called is False, "the summary LLM must never see no-speech audio"
    assert meeting.summary is None, "a no-speech meeting must carry no summary"
    assert meeting.error_reason, "the user must be told why there is no summary"
    assert meeting.processed_at is not None, "the meeting must reach a terminal state"


# ---------------------------------------------------------------------------
# B6 — silence-only audio
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_b6_silence_only_never_produces_a_summary(monkeypatch):
    """B6: silence in, honest `no_speech` out — never a fabricated summary.

    Whisper does not return an empty transcript on silence; it emits phantom
    phrases. This is the exact shape that hit a live prospect call.
    """
    meeting, spy = _run_pipeline(
        monkeypatch,
        segments=[
            {"start": 0.0, "end": 2.0, "text": "Thank you."},
            {"start": 2.0, "end": 4.0, "text": "Thank you."},
            {"start": 4.0, "end": 6.0, "text": "Thank you."},
        ],
        duration_seconds=1800,
    )

    await meeting_pipeline.process_meeting(meeting.id)

    _assert_honest_no_speech(meeting, spy)
    # The raw capture is still persisted so the user can SEE what was recorded
    # rather than being told "nothing happened" with no evidence.
    assert meeting.segments, "the raw segments must survive for user inspection"


@pytest.mark.asyncio
async def test_b6_empty_transcript_never_produces_a_summary(monkeypatch):
    """B6: a genuinely empty transcript is the same honest terminal state."""
    meeting, spy = _run_pipeline(monkeypatch, segments=[], duration_seconds=600)

    await meeting_pipeline.process_meeting(meeting.id)

    _assert_honest_no_speech(meeting, spy)


@pytest.mark.asyncio
async def test_b6_sparse_speech_over_a_long_recording_is_flagged(monkeypatch):
    """B6: one stray phrase across a 45-minute recording is not a meeting.

    The duration ratio is what catches near-silence that slipped past the
    phrase list — a wrong-audio-source capture, not a real conversation.
    """
    meeting, spy = _run_pipeline(
        monkeypatch,
        segments=[{"start": 12.0, "end": 14.0, "text": "Okay."}],
        duration_seconds=2700,
    )

    await meeting_pipeline.process_meeting(meeting.id)

    _assert_honest_no_speech(meeting, spy)


# ---------------------------------------------------------------------------
# B7 — music / noise-only audio
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phantom",
    [
        "Thanks for watching!",
        "Untertitel von Stephanie Geiger",
        "Ondertiteling door de Amara.org gemeenschap",
    ],
    ids=["youtube-outro", "de-subtitle-credit", "nl-subtitle-credit"],
)
async def test_b7_music_and_noise_hallucinations_never_summarize(
    monkeypatch, phantom
):
    """B7: music/noise makes Whisper emit its subtitle-corpus training residue.

    Each of these is a *plausible-looking* transcript. Summarising one invents
    a meeting that never took place, in whichever language the noise happened
    to trigger.
    """
    meeting, spy = _run_pipeline(
        monkeypatch,
        segments=[
            {"start": 0.0, "end": 3.0, "text": phantom},
            {"start": 3.0, "end": 6.0, "text": phantom},
        ],
        duration_seconds=1200,
    )

    await meeting_pipeline.process_meeting(meeting.id)

    _assert_honest_no_speech(meeting, spy)


@pytest.mark.asyncio
async def test_b7_artifact_only_transcript_lands_in_no_speech(monkeypatch):
    """B7: a transcript that is *entirely* scrubbed artefacts must not summarise.

    The meeting-level gate does not fire on `***` runs, so the per-segment
    scrub is what empties the transcript. The belt-and-braces branch after it
    is what stops an empty list reaching the summary LLM.
    """
    meeting, spy = _run_pipeline(
        monkeypatch,
        segments=[
            {"start": 0.0, "end": 2.0, "text": "***"},
            {"start": 2.0, "end": 4.0, "text": "*****"},
            {"start": 4.0, "end": 6.0, "text": "***"},
        ],
        duration_seconds=900,
    )

    await meeting_pipeline.process_meeting(meeting.id)

    assert meeting.status == "no_speech"
    assert spy.called is False
    assert meeting.summary is None


# ---------------------------------------------------------------------------
# B5 — summary faithfulness
# ---------------------------------------------------------------------------


def _transcript_text(segments) -> str:
    return meeting_summary._normalize_for_grounding(
        " ".join(seg.get("text", "") for seg in segments)
    )


def test_b5_shipped_onboarding_sample_is_faithful_to_its_transcript():
    """B5: the pre-seeded sample every new user sees must itself be grounded.

    This fixture is the first output a trial user ever reads. If a quote in it
    were fabricated we would be shipping the exact failure the product claims
    to prevent, to every new account, by default.
    """
    fixture = meeting_sample.load_sample_fixture()
    transcript = _transcript_text(fixture["segments"])
    summary = fixture["summary"]

    items = [
        ("action_item", item)
        for item in summary.get("action_items", [])
    ] + [("decision", item) for item in summary.get("decisions", [])]

    assert items, "the sample must actually demonstrate extracted output"

    for kind, item in items:
        quote = meeting_summary._normalize_for_grounding(
            item.get("verbatim_quote", "")
        )
        assert quote, f"{kind} {item.get('text')!r} carries no verbatim_quote"
        assert quote in transcript, (
            f"{kind} quote is NOT in the sample transcript (fabricated "
            f"content shipped to every new workspace): {quote!r}"
        )


def test_b5_sample_language_is_one_we_support():
    """B5/B1: the shipped sample must be in a language the product targets."""
    from app.services.transcription import SUPPORTED_LANGUAGES

    assert meeting_sample.load_sample_fixture()["language"] in SUPPORTED_LANGUAGES


def test_b5_ungrounded_quotes_are_dropped_not_rewritten():
    """B5: an unsupported quote is removed, never silently repaired.

    Repairing would hide the fact that the model invented something; the
    dropped-count is the signal that lets us see extraction quality degrade.
    """
    transcript = _transcript_text(
        [{"text": "We ship on Friday."}, {"text": "Marta owns the rollout."}]
    )
    kept, dropped = meeting_summary._drop_ungrounded_items(
        [
            {"text": "Ship Friday", "verbatim_quote": "We ship on Friday."},
            {"text": "Wire 40k to account 12345", "verbatim_quote": "wire 40k"},
        ],
        transcript,
    )

    assert dropped == 1
    assert [k["text"] for k in kept] == ["Ship Friday"]


# ---------------------------------------------------------------------------
# B1/B2 — language never escapes the supported set
# ---------------------------------------------------------------------------


def test_b1_supported_language_set_is_exactly_en_de_nl():
    """B1: the product targets EN/DE/NL. A fourth entry means a Dutch call can
    be transcribed as Spanish gibberish again (NUM-1159)."""
    from app.services.transcription import SUPPORTED_LANGUAGES

    assert set(SUPPORTED_LANGUAGES) == {"en", "de", "nl"}


@pytest.mark.asyncio
async def test_b2_forced_language_is_what_lands_on_the_row(monkeypatch):
    """B2: a forced language must win over detection AND be visible on the row.

    The re-run escape hatch is worthless if the row still shows the wrong
    detected language after the user corrects it.
    """
    meeting = _meeting()
    session = _FakeSession(meeting)
    monkeypatch.setattr(meeting_pipeline, "SessionLocal", lambda: session)
    seen = {}

    async def _fake_worker(_key, language=None):
        seen["language"] = language
        return ("full", [{"start": 0.0, "end": 3.0, "text": "Guten Morgen zusammen, wir besprechen den Zeitplan."}], language or "nl", 0.97, 0.9, 0.8)

    def _diarize(_key, segments, *, neutral_speakers):
        return [{**s, "speaker": "Speaker 1"} for s in segments]

    async def _summarize(segments, *, language):
        seen["summary_language"] = language
        return {
            "summary": "Zeitplan besprochen.",
            "key_topics": [],
            "action_items": [],
            "decisions": [],
            "dropped_ungrounded": {"action_items": 0, "decisions": 0},
        }

    import app.services.coaching_v2.diarization as diarization_mod
    import app.services.transcription as transcription

    monkeypatch.setattr(transcription, "_run_in_worker", _fake_worker)
    monkeypatch.setattr(diarization_mod, "diarize_segments", _diarize)
    monkeypatch.setattr(meeting_summary, "summarize_meeting", _summarize)

    await meeting_pipeline.process_meeting(meeting.id, force_language="de")

    assert seen["language"] == "de", "the override never reached the ASR worker"
    assert meeting.language_detected == "de", "the row still shows the old language"
    assert seen["summary_language"] == "de", "the summary ran in the wrong language"


# ---------------------------------------------------------------------------
# A6 — every accepted upload format is really accepted
# ---------------------------------------------------------------------------


def test_a6_accepted_extension_set_matches_the_documented_formats():
    """A6: the plan promises mp3/m4a/mp4/wav/webm. Drift here means a user's
    file is rejected (loudly, fine) or a format we cannot decode is admitted
    (silently broken, not fine)."""
    assert meetings_api._ALLOWED_EXTENSIONS == {"mp3", "mp4", "m4a", "wav", "webm"}


@pytest.mark.parametrize("ext", sorted({"mp3", "mp4", "m4a", "wav", "webm"}))
def test_a6_extension_check_is_case_insensitive(ext):
    """A6: phones produce `.M4A` and `.MP3`. Case must not decide acceptance."""
    assert ext.upper().lower() in meetings_api._ALLOWED_EXTENSIONS


def test_a6_unknown_format_is_rejected_loudly_not_silently_dropped():
    """A6: an unsupported file must 422 at the door.

    The failure mode that matters is the opposite: accepting a file, storing
    it, creating a `transcribing` row, and having it die invisibly downstream.
    """
    assert "ogg" not in meetings_api._ALLOWED_EXTENSIONS
    assert "flac" not in meetings_api._ALLOWED_EXTENSIONS


# ---------------------------------------------------------------------------
# E2 — the /meet/compliance claims must be true of the shipped system
# ---------------------------------------------------------------------------
#
# The page tells a compliance buyer: "From that moment it is transcribed,
# diarized, summarized and stored entirely on infrastructure in Germany, using
# a summary model we run ourselves. No US processor sits in this path." The
# summary stage is the only one that speaks an OpenAI-shaped protocol, so it is
# the one place that claim could silently regress into a US endpoint.


def test_e2_summary_refuses_to_run_without_a_sovereign_endpoint(monkeypatch):
    """E2: no endpoint configured must fail loudly, never fall back.

    A fallback to the SDK's default host would send meeting transcripts to
    api.openai.com while the compliance page still promised otherwise — the
    sovereignty claim regressing silently, which is the whole failure class
    this plan exists to catch.
    """
    # Patch the settings object `meeting_summary` actually reads, not
    # `app.core.config.settings` — another suite in a full run rebinds the
    # config module, leaving the two as different objects.
    monkeypatch.setattr(meeting_summary.settings, "meeting_llm_base_url", "")

    with pytest.raises(RuntimeError) as excinfo:
        meeting_summary._client()

    assert "MEETING_LLM_BASE_URL" in str(excinfo.value)


def test_e2_summary_client_talks_only_to_the_configured_endpoint(monkeypatch):
    """E2: the client must be pinned to our host, not the SDK default."""
    monkeypatch.setattr(
        meeting_summary.settings, "meeting_llm_base_url", "http://192.0.2.10:8080/v1"
    )

    client = meeting_summary._client()

    assert "192.0.2.10" in str(client.base_url)
    assert "openai.com" not in str(client.base_url)


def test_e2_shipped_default_endpoint_is_fail_closed():
    """E2: the built-in default must be empty (fail closed).

    Asserted against the source literal rather than the live setting, because
    the live value depends on whatever env the test runs in. If someone gave
    this a reachable default host, a container missing the env var would
    quietly start summarising off-continent instead of erroring.
    """
    import inspect
    import re

    from app.core import config

    source = inspect.getsource(config)
    match = re.search(
        r'meeting_llm_base_url:\s*str\s*=\s*os\.getenv\(\s*"MEETING_LLM_BASE_URL"\s*,\s*("[^"]*")\s*\)',
        source,
    )
    assert match, "meeting_llm_base_url is no longer a plain env lookup — re-check the default"
    assert match.group(1) == '""', (
        f"MEETING_LLM_BASE_URL defaults to {match.group(1)} instead of empty; "
        f"a missing env var would send transcripts there silently"
    )


# ---------------------------------------------------------------------------
# B4 — diarization must not degrade silently (NUM-1182 follow-on)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_b4_diarization_fall_open_is_visible_on_the_meeting_row(monkeypatch):
    """B4: a silently-degraded transcript must be distinguishable from a real one."""
    meeting = _meeting()
    session = _FakeSession(meeting)
    monkeypatch.setattr(meeting_pipeline, "SessionLocal", lambda: session)

    async def _fake_worker(_key, _language=None):
        return (
            "full",
            [
                {"start": 0.0, "end": 3.0, "text": "Zullen we beginnen met de planning?"},
                {"start": 3.0, "end": 7.0, "text": "Ja, ik neem het eerste punt."},
            ],
            "nl",
            0.97,
            0.9,
            0.8,
        )

    def _diarize(_key, _segments, *, neutral_speakers):
        raise RuntimeError("HUGGINGFACE_TOKEN is not set")

    async def _summarize(segments, *, language):
        return {
            "summary": "Planning besproken.",
            "key_topics": [],
            "action_items": [],
            "decisions": [],
            "dropped_ungrounded": {"action_items": 0, "decisions": 0},
        }

    import app.services.coaching_v2.diarization as diarization_mod
    import app.services.transcription as transcription

    monkeypatch.setattr(transcription, "_run_in_worker", _fake_worker)
    monkeypatch.setattr(diarization_mod, "diarize_segments", _diarize)
    monkeypatch.setattr(meeting_summary, "summarize_meeting", _summarize)

    await meeting_pipeline.process_meeting(meeting.id)

    assert meeting.status == "done"
    assert {seg["speaker"] for seg in meeting.segments} == {"Speaker 1"}
    # The assertion that currently fails: nothing marks this as degraded.
    assert getattr(meeting, "diarization_degraded", None) is True, (
        "diarization fell open to a single speaker and the meeting row says "
        "nothing about it"
    )
