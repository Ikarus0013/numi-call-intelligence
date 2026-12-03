"""Unit tests for the Vexa pull adapter's deterministic logic (NUM-1118).

Covers the parts that don't need a live Vexa/recording: field extraction, the
finished-gate, state persistence, and the full process_once flow against a mocked
Vexa meeting-api + /meetings/upload (httpx MockTransport). The exact live JSON
field names are confirmed against the first real capture; these tests pin the
contract the adapter assumes.

Run:  python -m pytest deploy/vexa-bot/meeting-pull-adapter/test_adapter.py -q
"""
from __future__ import annotations

import importlib
import os

import httpx
import pytest


def _load(monkeypatch, tmp_path, **env):
    base = {
        "VEXA_MEETING_API": "http://meeting-api:8080",
        "VEXA_USER_ID": "7",
        "NUMI_UPLOAD_URL": "http://app:8000",
        "NUMI_UPLOAD_TOKEN": "numi_rw_test",
        "STATE_FILE": str(tmp_path / "forwarded.json"),
        "UPLOAD_EXT": "wav",
    }
    base.update(env)
    for k, v in base.items():
        monkeypatch.setenv(k, v)
    import adapter as mod  # imported from the dir under test (conftest adds it to path)
    return importlib.reload(mod)


def test_first_and_finished_gate(monkeypatch, tmp_path):
    a = _load(monkeypatch, tmp_path)
    assert a._first({"recording_id": 5}, "id", "recording_id") == 5
    assert a._first({}, "id", default="x") == "x"
    # in-progress states are NOT ready; terminal/absent status IS ready
    assert a._is_finished({"status": "completed"}) is True
    assert a._is_finished({}) is True
    assert a._is_finished({"status": "recording"}) is False
    assert a._is_finished({"state": "processing"}) is False


def test_state_roundtrip(monkeypatch, tmp_path):
    a = _load(monkeypatch, tmp_path)
    assert a.load_state() == set()
    a.save_state({3, 1, 2})
    assert a.load_state() == {1, 2, 3}


def test_process_once_forwards_finished_recording(monkeypatch, tmp_path):
    a = _load(monkeypatch, tmp_path)
    uploaded = {}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/recordings":
            assert request.headers.get("x-user-id") == "7"
            return httpx.Response(200, json=[
                {"id": 42, "status": "completed", "media_file_id": 99, "title": "Q3 sync"},
                {"id": 43, "status": "recording"},  # in progress -> skipped
            ])
        if p == "/recordings/42/master":
            assert request.url.params.get("type") == "audio"
            return httpx.Response(200, json={"media_file_id": 99})
        if p == "/recordings/42/media/99/raw":
            return httpx.Response(200, content=b"RIFFfakewav")
        if p == "/meetings/upload":
            assert request.headers.get("authorization") == "Bearer numi_rw_test"
            assert request.url.params.get("title") == "Q3 sync"
            uploaded["body"] = request.content
            return httpx.Response(202, json={"meeting_id": "m1"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    seen = set()
    n = a.process_once(client, seen)

    assert n == 1
    assert seen == {42}                 # only the finished one
    assert uploaded["body"]             # audio bytes reached /meetings/upload
    assert a.load_state() == {42}       # persisted for dedup


def test_process_once_dedups_and_skips_bad_upload(monkeypatch, tmp_path):
    a = _load(monkeypatch, tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/recordings":
            return httpx.Response(200, json=[{"id": 7, "status": "completed", "media_file_id": 1}])
        if p == "/recordings/7/master":
            return httpx.Response(200, json={"media_file_id": 1})
        if p == "/recordings/7/media/1/raw":
            return httpx.Response(200, content=b"aud")
        if p == "/meetings/upload":
            return httpx.Response(500, text="boom")  # upstream error -> not marked seen
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    seen = set()
    assert a.process_once(client, seen) == 0
    assert seen == set()                # failed upload must NOT be deduped away

    # already-seen ids are skipped without any upload attempt
    seen2 = {7}
    assert a.process_once(client, seen2) == 0


def test_to_upload_bytes_wraps_raw_pcm_and_passes_containers():
    import wave, io
    import adapter as a

    # Headerless PCM (Vexa /raw?type=audio) -> wrapped in a decodable 16 kHz mono WAV.
    pcm = b"\x43\xc3\x81\x00" * 4000
    out, ext = a._to_upload_bytes(pcm, 16000, 1)
    assert ext == "wav"
    with wave.open(io.BytesIO(out), "rb") as w:
        assert w.getframerate() == 16000
        assert w.getnchannels() == 1
        assert w.getsampwidth() == 2
        assert w.readframes(w.getnframes()) == pcm  # samples preserved

    # A real container passes through untouched.
    webm = a._WEBM_MAGIC + b"rest-of-webm"
    assert a._to_upload_bytes(webm, 16000, 1) == (webm, "webm")


def test_media_meta_reads_metadata_then_defaults():
    import adapter as a
    rec = {"media_files": [{"type": "audio", "metadata": {"sample_rate": 48000, "channels": 2}}]}
    assert a._media_meta(rec) == (48000, 2)
    assert a._media_meta({}) == (16000, 1)


# --- NUM-1157 capture-sink silence guard ------------------------------------

def test_pcm_dbfs_levels():
    import array
    import adapter as a

    # All-zero PCM = dead sink -> -inf dBFS (well below any floor).
    silent = b"\x00\x00" * 8000
    assert a._pcm_dbfs(silent) == float("-inf")

    # Full-scale square wave -> ~0 dBFS.
    loud = array.array("h", [32767, -32768] * 8000).tobytes()
    assert a._pcm_dbfs(loud) > -1.0

    # No samples -> None (can't judge).
    assert a._pcm_dbfs(b"") is None
    assert a._pcm_dbfs(b"\x01") is None


def test_is_silent_pcm_only_flags_dead_raw_pcm():
    import array
    import adapter as a

    silent = b"\x00\x00" * 8000
    flagged, dbfs = a._is_silent_pcm(silent, "wav")
    assert flagged is True and dbfs == float("-inf")

    loud = array.array("h", [20000, -20000] * 8000).tobytes()
    flagged, _ = a._is_silent_pcm(loud, "wav")
    assert flagged is False

    # Real containers are never decoded/flagged here.
    assert a._is_silent_pcm(a._WEBM_MAGIC + b"x", "webm") == (False, None)
    assert a._is_silent_pcm(a._RIFF_MAGIC + b"x", "wav") == (False, None)


def test_process_once_refuses_silent_capture(monkeypatch, tmp_path):
    a = _load(monkeypatch, tmp_path)
    silent_pcm = b"\x00\x00" * 16000  # 1s of dead 16 kHz mono
    attempted_upload = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/recordings":
            return httpx.Response(200, json=[{"id": 5, "status": "completed", "media_file_id": 1}])
        if p == "/recordings/5/master":
            return httpx.Response(200, json={"media_file_id": 1})
        if p == "/recordings/5/media/1/raw":
            return httpx.Response(200, content=silent_pcm)
        if p == "/meetings/upload":
            attempted_upload["n"] += 1
            return httpx.Response(202, json={"meeting_id": "m1"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    seen = set()
    # Silent capture is NOT forwarded, but IS marked seen so we stop re-pulling it.
    assert a.process_once(client, seen) == 0
    assert attempted_upload["n"] == 0
    assert seen == {5}
    assert a.load_state() == {5}


# --- NUM-1176 capture->inviter binding ---------------------------------------

def test_native_meeting_id_extraction():
    import adapter as a
    # Top-level (whatever Vexa calls it), nested meeting object, and absent.
    assert a._native_meeting_id({"native_meeting_id": "https://t/x"}) == "https://t/x"
    assert a._native_meeting_id({"meeting": {"native_meeting_id": "abc-defg-hij"}}) == "abc-defg-hij"
    assert a._native_meeting_id({"meeting": {"native_id": 12}}) == "12"
    assert a._native_meeting_id({"meeting": "not-a-dict"}) is None
    assert a._native_meeting_id({"native_meeting_id": "   "}) is None
    assert a._native_meeting_id({}) is None


def test_upload_carries_native_meeting_id_binding(monkeypatch, tmp_path):
    """The upload must echo the Vexa-native meeting id so the backend can land
    the capture in the INVITING workspace, not the token's (the Acme bug)."""
    a = _load(monkeypatch, tmp_path)
    seen_params = {}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/recordings":
            return httpx.Response(200, json=[{
                "id": 42, "status": "completed", "media_file_id": 99,
                "title": "Q3 sync", "native_meeting_id": "https://teams.microsoft.com/l/x",
            }])
        if p == "/recordings/42/master":
            return httpx.Response(200, json={"media_file_id": 99})
        if p == "/recordings/42/media/99/raw":
            return httpx.Response(200, content=b"RIFFfakewav")
        if p == "/meetings/upload":
            seen_params.update(request.url.params)
            return httpx.Response(202, json={"meeting_id": "m1"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert a.process_once(client, set()) == 1
    assert seen_params["native_meeting_id"] == "https://teams.microsoft.com/l/x"


def test_unbound_upload_422_is_terminal_and_loud(monkeypatch, tmp_path):
    """A 422 means the backend refused to bind the capture to any invite. A
    retry can never succeed, so the recording is marked seen (with a loud log)
    instead of re-downloading the master forever."""
    a = _load(monkeypatch, tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/recordings":
            return httpx.Response(200, json=[{"id": 8, "status": "completed", "media_file_id": 1}])
        if p == "/recordings/8/master":
            return httpx.Response(200, json={"media_file_id": 1})
        if p == "/recordings/8/media/1/raw":
            return httpx.Response(200, content=b"RIFFfakewav")
        if p == "/meetings/upload":
            return httpx.Response(422, json={"detail": "no invite"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    seen = set()
    assert a.process_once(client, seen) == 0
    assert seen == {8}


def test_silent_capture_reports_failure_to_inviter(monkeypatch, tmp_path):
    """A gate-refused capture must surface as a failed meeting row for the
    inviter: the adapter POSTs /meetings/capture-failed with the binding id and
    the honest reason, and only then marks the recording seen."""
    a = _load(monkeypatch, tmp_path)
    silent_pcm = b"\x00\x00" * 16000
    reported = {}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/recordings":
            return httpx.Response(200, json=[{
                "id": 5, "status": "completed", "media_file_id": 1,
                "native_meeting_id": "https://teams.microsoft.com/l/x",
            }])
        if p == "/recordings/5/master":
            return httpx.Response(200, json={"media_file_id": 1})
        if p == "/recordings/5/media/1/raw":
            return httpx.Response(200, content=silent_pcm)
        if p == "/meetings/capture-failed":
            assert request.headers.get("authorization") == "Bearer numi_rw_test"
            import json as _json
            reported.update(_json.loads(request.content))
            return httpx.Response(200, json={"meeting_id": "m2", "status": "no_speech"})
        if p == "/meetings/upload":
            raise AssertionError("silent capture must never reach /meetings/upload")
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    seen = set()
    assert a.process_once(client, seen) == 0
    assert reported["native_meeting_id"] == "https://teams.microsoft.com/l/x"
    assert reported["recording_id"] == "5"
    assert "No audio captured" in reported["reason"]
    assert seen == {5}


def test_silent_capture_report_failure_retries_next_poll(monkeypatch, tmp_path):
    """If the capture-failed report can't be delivered (5xx/network), the
    recording is NOT marked seen — the refusal must not silently vanish."""
    a = _load(monkeypatch, tmp_path)
    silent_pcm = b"\x00\x00" * 16000

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/recordings":
            return httpx.Response(200, json=[{
                "id": 6, "status": "completed", "media_file_id": 1,
                "native_meeting_id": "https://teams.microsoft.com/l/y",
            }])
        if p == "/recordings/6/master":
            return httpx.Response(200, json={"media_file_id": 1})
        if p == "/recordings/6/media/1/raw":
            return httpx.Response(200, content=silent_pcm)
        if p == "/meetings/capture-failed":
            return httpx.Response(500, text="boom")
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    seen = set()
    assert a.process_once(client, seen) == 0
    assert seen == set()  # retried next poll, not dropped


# --- NUM-1158 headerless-webm decode-validity guard ---------------------------

def test_looks_headerless_webm_detection():
    import adapter as a
    # The two byte-level shapes proven by num1158-capture-triage:
    assert a._looks_headerless_webm(b"\x43\xb6\x75\x01" + b"\x00" * 64)          # starts mid-Cluster (truncated ID)
    assert a._looks_headerless_webm(b"\x00" * 32 + b"\x1f\x43\xb6\x75" + b"\x00" * 32)  # full Cluster marker inside
    # Real containers and plain PCM must NOT trip it:
    assert not a._looks_headerless_webm(a._WEBM_MAGIC + b"\x1f\x43\xb6\x75rest")  # valid EBML header -> passthrough
    assert not a._looks_headerless_webm(a._RIFF_MAGIC + b"fakewav")
    assert not a._looks_headerless_webm(b"\x01\x02" * 1000)                       # ordinary PCM


def test_process_once_refuses_headerless_webm(monkeypatch, tmp_path):
    """Headerless compressed WebM must never be wrapped as PCM (it decodes to loud
    noise that beats the RMS floor and Whisper hallucinates on it). Refused, reported
    to /meetings/capture-failed, and marked seen."""
    a = _load(monkeypatch, tmp_path)
    headerless = b"\x43\xb6\x75\x01" + bytes(range(256)) * 16  # mid-Cluster start, loud-as-PCM bytes
    calls = {"upload": 0, "fail": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/recordings":
            return httpx.Response(200, json=[{
                "id": 7, "status": "completed", "media_file_id": 1,
                "native_meeting_id": "abc-defg-hij",
            }])
        if p == "/recordings/7/master":
            return httpx.Response(200, json={"media_file_id": 1})
        if p == "/recordings/7/media/1/raw":
            return httpx.Response(200, content=headerless)
        if p == "/meetings/upload":
            calls["upload"] += 1
            return httpx.Response(202, json={"meeting_id": "m1"})
        if p == "/meetings/capture-failed":
            calls["fail"] += 1
            return httpx.Response(200, json={})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    seen = set()
    assert a.process_once(client, seen) == 0
    assert calls["upload"] == 0          # garbage never reaches the pipeline
    assert calls["fail"] == 1            # inviter gets an honest terminal failure
    assert seen == {7}
    assert a.load_state() == {7}


# --- NUM-1158 v0.12.16 native-id resolution via GET /bots ---------------------

def test_resolve_native_id_via_bots_surface(monkeypatch, tmp_path):
    """v0.12.16 recording JSON carries only meeting_id; the id must resolve through
    GET /bots {"meetings":[...]} (shape proven live, run 30004990249). Without it the
    upload goes unbound and bind-or-422 refuses every capture."""
    a = _load(monkeypatch, tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/bots":
            return httpx.Response(200, json={"meetings": [
                {"id": 1, "native_meeting_id": "yrj-mezv-esz",
                 "constructed_meeting_url": "https://meet.google.com/yrj-mezv-esz",
                 "status": "completed"},
            ], "has_more": False})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    # Embedded id still wins (old shape) — no /bots call needed.
    assert a.resolve_native_meeting_id(client, {"native_meeting_id": "abc"}) == "abc"
    # v0.12.16 shape: only meeting_id -> resolved via /bots.
    assert a.resolve_native_meeting_id(client, {"meeting_id": 1}) == "yrj-mezv-esz"
    # Unknown meeting -> None (refusal path handles it honestly).
    assert a.resolve_native_meeting_id(client, {"meeting_id": 99}) is None
    assert a.resolve_native_meeting_id(client, {}) is None


def test_resolve_native_id_falls_back_to_constructed_url(monkeypatch, tmp_path):
    a = _load(monkeypatch, tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/bots":
            return httpx.Response(200, json={"meetings": [
                {"id": 2, "constructed_meeting_url": "https://meet.google.com/abc-defg-hij"},
            ]})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert a.resolve_native_meeting_id(client, {"meeting_id": 2}) == "abc-defg-hij"


# --- NUM-1158 finalize-race gate ----------------------------------------------

def _race_handler_factory(a, finalized: bool, body: bytes, expected: int,
                          completed_at: str | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        media = {
            "id": 9, "type": "audio", "chunk_count": 11,
            "assembled_chunk_count": 11 if finalized else 1,
            "finalized_at": "2026-07-23T12:05:48Z" if finalized else None,
            "file_size_bytes": expected,
            "metadata": {"sample_rate": 16000},
        }
        rec = {"id": 77, "status": "completed", "meeting_id": 3, "media_files": [media]}
        if completed_at is not None:
            rec["completed_at"] = completed_at
        if p == "/recordings":
            return httpx.Response(200, json=[rec])
        if p == "/recordings/77/master":
            return httpx.Response(200, json={"media_file_id": 9})
        if p == "/recordings/77/media/9/raw":
            return httpx.Response(200, content=body)
        if p == "/bots":
            return httpx.Response(200, json={"meetings": [
                {"id": 3, "native_meeting_id": "bya-gavt-oig"}]})
        if p == "/meetings/upload":
            handler.uploads += 1
            return httpx.Response(202, json={"meeting_id": "m1"})
        return httpx.Response(404)
    handler.uploads = 0
    return handler


def test_process_once_waits_for_finalized_master(monkeypatch, tmp_path):
    """`completed` lands ~30s before the finalizer assembles the master (live incident
    bya-gavt-oig: 241KB of a 2.4MB capture forwarded -> one-sentence transcript).
    An unfinalized master must be skipped WITHOUT marking seen."""
    a = _load(monkeypatch, tmp_path)
    h = _race_handler_factory(a, finalized=False, body=b"RIFFpartial", expected=2396567)
    client = httpx.Client(transport=httpx.MockTransport(h))
    seen = set()
    assert a.process_once(client, seen) == 0
    assert h.uploads == 0
    assert seen == set()          # NOT seen -> retried next poll


def test_process_once_rejects_partial_byte_count(monkeypatch, tmp_path):
    """Finalized metadata but short bytes (mid-assembly read) -> retry, never forward."""
    a = _load(monkeypatch, tmp_path)
    h = _race_handler_factory(a, finalized=True, body=b"RIFF" + b"x" * 100, expected=2396567)
    client = httpx.Client(transport=httpx.MockTransport(h))
    seen = set()
    assert a.process_once(client, seen) == 0
    assert h.uploads == 0
    assert seen == set()


def test_process_once_forwards_finalized_full_master(monkeypatch, tmp_path):
    a = _load(monkeypatch, tmp_path)
    body = b"RIFF" + b"y" * 200
    h = _race_handler_factory(a, finalized=True, body=body, expected=len(body))
    client = httpx.Client(transport=httpx.MockTransport(h))
    seen = set()
    assert a.process_once(client, seen) == 1
    assert h.uploads == 1
    assert seen == {77}


def test_upload_carries_recording_id_for_backend_dedupe(monkeypatch, tmp_path):
    """NUM-1191: every capture upload must carry its Vexa recording id — that is
    the key the backend uses to keep a re-forward on ONE meeting row."""
    a = _load(monkeypatch, tmp_path)
    seen_params = {}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/recordings":
            return httpx.Response(200, json=[{
                "id": 315436298988, "status": "completed", "media_file_id": 9,
                "native_meeting_id": "bya-gavt-oig",
            }])
        if p.endswith("/master"):
            return httpx.Response(200, json={"media_file_id": 9})
        if p.endswith("/raw"):
            return httpx.Response(200, content=b"RIFFfullmaster")
        if p == "/meetings/upload":
            seen_params.update(request.url.params)
            return httpx.Response(202, json={"meeting_id": "m1", "created": True})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert a.process_once(client, set()) == 1
    assert seen_params["recording_id"] == "315436298988"


def test_save_state_never_shrinks_the_file(monkeypatch, tmp_path):
    """NUM-1191 root cause: overlapping adapter processes made the state file go
    14 -> 13 ids, and the dropped recording was forwarded a second time. A save
    must union with what is on disk, so an id can only ever be added."""
    a = _load(monkeypatch, tmp_path)
    a.save_state({1, 2, 3})
    # A process that booted before id 3 was recorded saves its stale set.
    a.save_state({1, 2})
    assert a.load_state() == {1, 2, 3}


# --- capture nonce binding (NUM-1335) ----------------------------------------

def test_upload_carries_capture_nonce_from_orchestrator(monkeypatch, tmp_path):
    """The upload must carry the per-invite SECRET fetched from the orchestrator
    — the native meeting id alone is guessable and no longer binds a workspace."""
    a = _load(monkeypatch, tmp_path, ORCHESTRATOR_BASE="http://orch:18081")
    seen_params = {}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/recordings":
            return httpx.Response(200, json=[{
                "id": 42, "status": "completed", "media_file_id": 99,
                "title": "Q3 sync", "native_meeting_id": "abc-defg-hij",
            }])
        if p == "/capture-binding":
            assert request.url.params["native_meeting_id"] == "abc-defg-hij"
            return httpx.Response(200, json={"capture_nonce": "n-secret-42", "session_id": "s1"})
        if p == "/recordings/42/master":
            return httpx.Response(200, json={"media_file_id": 99})
        if p == "/recordings/42/media/99/raw":
            return httpx.Response(200, content=b"RIFFfakewav")
        if p == "/meetings/upload":
            seen_params.update(request.url.params)
            return httpx.Response(202, json={"meeting_id": "m1"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert a.process_once(client, set()) == 1
    assert seen_params["capture_nonce"] == "n-secret-42"
    assert seen_params["native_meeting_id"] == "abc-defg-hij"


def test_lost_binding_uploads_nonceless_and_backend_refusal_is_terminal(monkeypatch, tmp_path):
    """Orchestrator lost the session (restart mid-meeting): no nonce to fetch.
    The upload goes out WITHOUT capture_nonce, the backend refuses (422,
    fail-closed — CEO call 2026-07-31), and the refusal is terminal, not an
    endless retry."""
    a = _load(monkeypatch, tmp_path, ORCHESTRATOR_BASE="http://orch:18081")
    seen_params = {}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/recordings":
            return httpx.Response(200, json=[{
                "id": 8, "status": "completed", "media_file_id": 1,
                "native_meeting_id": "abc-defg-hij",
            }])
        if p == "/capture-binding":
            return httpx.Response(404, json={"detail": "no capture binding"})
        if p == "/recordings/8/master":
            return httpx.Response(200, json={"media_file_id": 1})
        if p == "/recordings/8/media/1/raw":
            return httpx.Response(200, content=b"RIFFfakewav")
        if p == "/meetings/upload":
            seen_params.update(request.url.params)
            return httpx.Response(422, json={"detail": "no invite for this nonce"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    seen = set()
    assert a.process_once(client, seen) == 0
    assert "capture_nonce" not in seen_params
    assert seen == {8}


def test_capture_failure_report_carries_nonce(monkeypatch, tmp_path):
    """A silence-gate refusal binds to the inviter the same way an upload does:
    by the nonce, so the honest no_speech row lands in the right workspace."""
    a = _load(monkeypatch, tmp_path, ORCHESTRATOR_BASE="http://orch:18081")
    import json as _json
    reported = {}
    silent_pcm = b"\x00\x00" * 16000

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/recordings":
            return httpx.Response(200, json=[{
                "id": 9, "status": "completed", "media_file_id": 2,
                "native_meeting_id": "abc-defg-hij",
            }])
        if p == "/capture-binding":
            return httpx.Response(200, json={"capture_nonce": "n-silent-9", "session_id": "s2"})
        if p == "/recordings/9/master":
            return httpx.Response(200, json={"media_file_id": 2})
        if p == "/recordings/9/media/2/raw":
            return httpx.Response(200, content=silent_pcm)
        if p == "/meetings/capture-failed":
            reported.update(_json.loads(request.content))
            return httpx.Response(200, json={"meeting_id": "m9", "status": "no_speech"})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    seen = set()
    assert a.process_once(client, seen) == 0
    assert reported["capture_nonce"] == "n-silent-9"
    assert reported["native_meeting_id"] == "abc-defg-hij"
    assert seen == {9}


def test_finalize_overdue_window(monkeypatch, tmp_path):
    """NUM-1700 force-finalize window: only terminal recordings older than the
    grace but younger than the max age qualify; no timestamp means never."""
    a = _load(monkeypatch, tmp_path)
    from datetime import datetime, timedelta, timezone

    def iso(dt):
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"

    now = datetime.now(timezone.utc)
    assert a._finalize_overdue({"completed_at": iso(now)}) is False  # normal NUM-1158 wait
    assert a._finalize_overdue({"completed_at": iso(now - timedelta(minutes=10))}) is True
    assert a._finalize_overdue({"created_at": iso(now - timedelta(minutes=10))}) is True  # fallback key
    # months-old never-finalized junk (7 live on the old box) must stay stuck:
    assert a._finalize_overdue({"completed_at": iso(now - timedelta(days=60))}) is False
    assert a._finalize_overdue({}) is False
    assert a._finalize_overdue({"completed_at": "garbage"}) is False


def test_process_once_forces_finalize_after_grace(monkeypatch, tmp_path):
    """NUM-1700: Vexa v0.12.16 never stamped finalized_at on the live e2e meeting
    (stuck `completed` 18 min); past the grace window the adapter must call
    finalize-on-read itself and forward, not wait forever."""
    a = _load(monkeypatch, tmp_path)
    from datetime import datetime, timedelta, timezone
    old_ts = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    body = b"RIFF" + b"y" * 200
    h = _race_handler_factory(a, finalized=False, body=body, expected=len(body),
                              completed_at=old_ts)
    client = httpx.Client(transport=httpx.MockTransport(h))
    seen = set()
    assert a.process_once(client, seen) == 1
    assert h.uploads == 1
    assert seen == {77}


def test_process_once_still_waits_inside_grace(monkeypatch, tmp_path):
    """A just-completed unfinalized recording keeps the NUM-1158 wait (the race
    gate) — the force path only opens after FINALIZE_GRACE_SEC."""
    a = _load(monkeypatch, tmp_path)
    from datetime import datetime, timezone
    fresh_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    h = _race_handler_factory(a, finalized=False, body=b"RIFFpartial", expected=2396567,
                              completed_at=fresh_ts)
    client = httpx.Client(transport=httpx.MockTransport(h))
    seen = set()
    assert a.process_once(client, seen) == 0
    assert h.uploads == 0
    assert seen == set()
