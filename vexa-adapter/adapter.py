"""Vexa meeting-end pull adapter (NUM-1118, Phase A scope item 3).

Bridges the self-hosted Vexa capture stack (v012, capture-only) to our existing
pipeline. Vexa records each meeting to its own store; when a meeting finishes,
this adapter pulls the FULL recording and does ONE POST to /meetings/upload, so
it lands as a single processed /meetings row (transcript + summary) on our EU
large-v3. One upload per meeting — no fragmentation.

Why pull-on-finish (not intercept the STT stream): Vexa transcribes in realtime
VAD-split ~15s segments; forwarding those would fragment one meeting into dozens
of rows. Vexa's own meeting/recording lifecycle knows when a meeting is done and
holds the complete master, so we pull that. See ../INTEGRATION.md.

Verified Vexa meeting-api routes (v012, OpenAPI probe 2026-07-10, run 29111550809):
  GET /recordings                                   -> list (header x-user-id scopes it)
  GET /recordings/{id}                              -> recording detail (id is integer)
  GET /recordings/{id}/master?type=audio            -> finalize-on-read (builds master)
  GET /recordings/{id}/media/{media_file_id}/raw?type=audio -> raw audio bytes

The exact JSON field names for a recording (status / media_file_id / title) are not in
the OpenAPI (untyped response) and are confirmed against the first real capture — this
adapter logs the raw record once and reads fields defensively via _first().

Env:
  VEXA_MEETING_API   base URL of Vexa meeting-api (e.g. http://meeting-api:8080 on the
                     compose net, or http://localhost:18080 on the host). No trailing slash.
  VEXA_USER_ID       x-user-id whose recordings we pull (the notetaker bot's user).
  NUMI_UPLOAD_URL    our API base for POST /meetings/upload (app box; NOT the compute box).
  NUMI_UPLOAD_TOKEN  write-capable API token (numi_rw_, NUM-1123). NUM-1176: this is the
                     bot's CREDENTIAL only — it no longer decides where a capture lands.
                     NUM-1335: every upload carries the per-invite capture_nonce fetched
                     from the orchestrator (the meeting id alone is guessable and no
                     longer binds); the backend lands the row in the workspace whose
                     invite minted that nonce, and an upload that cannot be bound is
                     refused (422), never misdelivered.
  ORCHESTRATOR_BASE  base URL of the NUM-1119 orchestrator (e.g. http://localhost:18081),
                     used to fetch the capture_nonce binding per recording (NUM-1335).
                     Unset -> uploads go out nonce-less and the backend refuses them.
  ORCHESTRATOR_KEY   optional X-Numi-Orchestrator-Key header value for the above.
  POLL_INTERVAL_SEC  poll cadence (default 30).
  STATE_FILE         JSON file of already-forwarded recording ids (default /state/forwarded.json).
  UPLOAD_EXT         wav | webm (default wav; must be in the backend whitelist).
"""
from __future__ import annotations

import array
import io
import json
import math
import os
import re
import sys
import time
import wave
from datetime import datetime, timezone
from pathlib import Path

import httpx

# Vexa's /raw?type=audio returns DECODED, headerless PCM (verified live NUM-1127:
# the bytes start 43 c3 81 00, not an EBML/RIFF header) — ffmpeg rejects it as
# "Invalid data" unless we wrap it. These magics let us pass a real container through
# untouched and only wrap when it's raw PCM.
_WEBM_MAGIC = b"\x1a\x45\xdf\xa3"
_RIFF_MAGIC = b"RIFF"

# NUM-1158 decode-validity guard. Byte-level forensics (num1158-capture-triage,
# PRs #356-#360) proved the v012 record-chunker can store chunks WITHOUT the WebM
# init segment (EBML+Segment+Tracks): the object starts mid-Cluster. /raw serves
# those bytes faithfully; wrapping them in a WAV header "decodes" to loud white
# noise (~-4.8 dBFS = uniform-random-bytes signature), which sails past the
# NUM-1157 RMS silence floor and makes Whisper hallucinate a transcript. Detect
# the two observed shapes before ever wrapping bytes as PCM:
#   - a full Matroska Cluster ID (1A45.. is absent but 1F 43 B6 75 appears), or
#   - the payload STARTS with a truncated Cluster ID (43 B6 75).
# Chance of a false hit in genuine s16 PCM is ~2^-32 per 4-byte window — negligible.
_WEBM_CLUSTER_ID = b"\x1f\x43\xb6\x75"
_WEBM_CLUSTER_TRUNC = b"\x43\xb6\x75"


def _looks_headerless_webm(audio: bytes) -> bool:
    """True when bytes are compressed WebM missing its init segment — NOT decodable
    audio, and never safe to wrap as PCM (NUM-1158)."""
    if audio[:4] in (_WEBM_MAGIC, _RIFF_MAGIC):
        return False  # a real container; passthrough handles it
    return audio.startswith(_WEBM_CLUSTER_TRUNC) or _WEBM_CLUSTER_ID in audio

# NUM-1157 capture-sink guard. LIVE INCIDENT (2026-07-15, Ruben/Zaandata call):
# the bot joined and was admitted, yet Vexa recorded a flat ~-91 dBFS "silence"
# and Whisper hallucinated "Thank you." over it. We must NEVER forward a silent
# capture to /meetings/upload: an empty room summarised as a real meeting is
# worse than an honest failure. This guard measures the PCM level before upload
# and refuses anything at or below the dead-device floor.
#
# NUM-1158 root-cause correction: the v012 bot does NOT capture via PulseAudio,
# and it is NOT headless. It launches headful Chromium under Xvfb (entrypoint.sh
# starts Xvfb :99 + fluxbox + PulseAudio; @vexa/remote-browser defaults
# headless:false) and taps remote-participant audio IN-PAGE — a WebRTC hook
# mirrors each remote track into a hidden <audio> element, mixed through a Web
# Audio AudioContext (services/bot/src/capture-bridge.ts). PulseAudio's
# tts_sink→virtual_mic is only the bot's SPEAK/TTS output path, which is off for
# our capture-only pilot. So a silent WAV here means the in-page capture hook
# never attached (raced the join, or a platform DOM/selector change), NOT a dead
# PulseAudio sink. Diagnose the page-side capture, not the OS audio graph —
# RUNBOOK.md §3.
#
# -60 dBFS is ~1000x quieter than normal speech (which sits around -20 dBFS) and
# comfortably above a live-but-quiet room (~-45 dBFS). A truly dead capture reads
# ~-91 dBFS (the s16 quantisation floor), so -60 cleanly separates "nothing was
# captured" from "a soft-spoken meeting". Overridable via env.
_SILENCE_DBFS_FLOOR = float(os.environ.get("CAPTURE_SILENCE_DBFS", "-60.0"))

VEXA_MEETING_API = os.environ.get("VEXA_MEETING_API", "").rstrip("/")
VEXA_USER_ID = os.environ.get("VEXA_USER_ID", "")
NUMI_UPLOAD_URL = os.environ.get("NUMI_UPLOAD_URL", "").rstrip("/")
NUMI_UPLOAD_TOKEN = os.environ.get("NUMI_UPLOAD_TOKEN", "")
ORCHESTRATOR_BASE = os.environ.get("ORCHESTRATOR_BASE", "").rstrip("/")
ORCHESTRATOR_KEY = os.environ.get("ORCHESTRATOR_KEY", "")
POLL_INTERVAL_SEC = int(os.environ.get("POLL_INTERVAL_SEC", "30"))
# NUM-1700: force finalize-on-read once a terminal recording has gone this long
# without Vexa stamping finalized_at (normal auto-finalize lands ~30s after end).
FINALIZE_GRACE_SEC = int(os.environ.get("FINALIZE_GRACE_SEC", "300"))
# ...but never force one older than this: a redeployed adapter must not flush
# months-old never-finalized sessions into the app as brand-new meetings.
FINALIZE_FORCE_MAX_AGE_SEC = int(os.environ.get("FINALIZE_FORCE_MAX_AGE_SEC", str(48 * 3600)))
STATE_FILE = Path(os.environ.get("STATE_FILE", "/state/forwarded.json"))
UPLOAD_EXT = os.environ.get("UPLOAD_EXT", "wav").lstrip(".")

_ALLOWED_EXT = {"mp3", "mp4", "m4a", "wav", "webm"}


def _log(msg: str) -> None:
    print(f"[pull-adapter] {msg}", flush=True)


def _first(rec: dict, *keys, default=None):
    """Read the first present key — the recording JSON shape is confirmed live."""
    for k in keys:
        if isinstance(rec, dict) and rec.get(k) is not None:
            return rec[k]
    return default


def load_state() -> set:
    try:
        return set(json.loads(STATE_FILE.read_text()))
    except Exception:
        return set()


def save_state(seen: set) -> None:
    """Persist the forwarded-ids set, never shrinking it (NUM-1191).

    LIVE INCIDENT (2026-07-23): three container restarts inside four minutes
    overlapped two adapter processes, and the later one wrote its stale set
    over the fresher file — the boot logs show `14 already-forwarded` twice and
    then `13`. The dropped id was re-forwarded and produced a second meeting
    row. A whole-file write is a read-modify-write, so union with what is on
    disk and rename atomically: a forwarded id can then only ever be added.
    (The backend keys the row on the recording id too — this file is the first
    line of defence, not the only one.)
    """
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        merged = sorted(load_state() | seen)
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged))
        tmp.replace(STATE_FILE)
    except Exception as e:  # never let state I/O kill the loop
        _log(f"WARN could not persist state: {e}")


def _vexa_headers() -> dict:
    return {"x-user-id": VEXA_USER_ID} if VEXA_USER_ID else {}


def list_recordings(client: httpx.Client) -> list:
    r = client.get(f"{VEXA_MEETING_API}/recordings", headers=_vexa_headers(), timeout=15)
    r.raise_for_status()
    data = r.json()
    # Tolerate either a bare list or {"recordings": [...]}.
    return data if isinstance(data, list) else data.get("recordings", [])


def finalize_master(client: httpx.Client, rid) -> dict:
    r = client.get(
        f"{VEXA_MEETING_API}/recordings/{rid}/master",
        params={"type": "audio"},
        headers=_vexa_headers(),
        timeout=120,  # finalize-on-read may build the master
    )
    r.raise_for_status()
    return r.json()


def download_raw(client: httpx.Client, rid, media_file_id) -> bytes:
    r = client.get(
        f"{VEXA_MEETING_API}/recordings/{rid}/media/{media_file_id}/raw",
        params={"type": "audio"},
        headers=_vexa_headers(),
        timeout=300,
    )
    r.raise_for_status()
    return r.content


def _media_meta(rec: dict) -> tuple[int, int]:
    """(sample_rate, channels) for the recording's audio, with sane capture-only defaults
    (Vexa records 16 kHz mono for ASR). Read from the first audio media file's metadata."""
    for mf in rec.get("media_files") or []:
        md = mf.get("metadata") or {}
        sr = md.get("sample_rate")
        if sr:
            return int(sr), int(md.get("channels") or 1)
    return 16000, 1


def _to_upload_bytes(audio: bytes, sample_rate: int, channels: int) -> tuple[bytes, str]:
    """Return (bytes, ext) ready for /meetings/upload. A real container (webm/wav) passes
    through; otherwise the headerless PCM from /raw?type=audio is wrapped in a 16-bit WAV
    header so the pipeline's ffmpeg can decode it (verified live, NUM-1127)."""
    if audio[:4] == _WEBM_MAGIC:
        return audio, "webm"
    if audio[:4] == _RIFF_MAGIC:
        return audio, "wav"
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels or 1)
        w.setsampwidth(2)  # s16le
        w.setframerate(sample_rate or 16000)
        w.writeframes(audio)
    return buf.getvalue(), "wav"


def _pcm_dbfs(audio: bytes) -> float | None:
    """Peak-normalised RMS level of headerless s16le PCM, in dBFS. Returns None
    when there are no samples (can't judge). 0 dBFS = full scale; a dead capture
    device floors around -91 dBFS. Pure stdlib (no numpy/audioop) so it runs in
    the slim adapter image and is unit-testable without audio libs."""
    if len(audio) < 2:
        return None
    samples = array.array("h")
    # Drop a trailing odd byte defensively; s16le is 2 bytes/sample.
    samples.frombytes(audio[: len(audio) - (len(audio) % 2)])
    if not samples:
        return None
    sum_sq = 0
    for s in samples:
        sum_sq += s * s
    rms = math.sqrt(sum_sq / len(samples))
    if rms <= 0.0:
        return float("-inf")
    return 20.0 * math.log10(rms / 32768.0)


def _is_silent_pcm(audio: bytes, ext: str) -> tuple[bool, float | None]:
    """(is_silent, dbfs) for the raw-PCM path. Only judges bytes we wrapped
    ourselves into WAV from headerless PCM — a real container (webm, or a WAV
    that arrived with a RIFF header) is passed through untouched and never
    flagged here, because we don't decode it in the adapter."""
    if audio[:4] == _WEBM_MAGIC or audio[:4] == _RIFF_MAGIC:
        return False, None
    dbfs = _pcm_dbfs(audio)
    if dbfs is None:
        return False, None
    return dbfs <= _SILENCE_DBFS_FLOOR, dbfs


def _native_meeting_id(rec: dict) -> str | None:
    """The platform-native meeting id for this recording — the ONE identifier
    shared between the Vexa capture stack and our invite flow (the orchestrator
    spawned the bot with it, NUM-1119; the inviting workspace stored it on its
    bot_invites row, NUM-1176). Read defensively like everything else in the
    untyped recording JSON: top-level first, then a nested meeting object."""
    nid = _first(rec, "native_meeting_id", "meeting_native_id", "native_id")
    if nid is None:
        meeting = rec.get("meeting")
        if isinstance(meeting, dict):
            nid = _first(meeting, "native_meeting_id", "native_id", "meeting_id")
    if nid is None:
        return None
    nid = str(nid).strip()
    return nid or None


def resolve_native_meeting_id(client: httpx.Client, rec: dict) -> str | None:
    """NUM-1158 (v0.12.16): the recording JSON no longer embeds a native meeting id —
    it carries only the integer `meeting_id` FK. Proven live on the box: GET /bots
    returns {"meetings": [{"id": <meeting_id>, "native_meeting_id": "...",
    "constructed_meeting_url": "...", ...}]} INCLUDING completed meetings. Resolve
    through that surface when the recording itself has nothing. Without this, every
    capture uploads unbound and the backend's bind-or-422 (NUM-1176) refuses it —
    the whole pilot silently stops landing meetings."""
    nid = _native_meeting_id(rec)
    if nid is not None:
        return nid
    meeting_id = rec.get("meeting_id")
    if meeting_id is None:
        return None
    try:
        r = client.get(f"{VEXA_MEETING_API}/bots", headers=_vexa_headers(), timeout=15)
        r.raise_for_status()
        body = r.json()
    except Exception as e:  # noqa: BLE001 — resolution is best-effort; caller handles None
        _log(f"WARN native-id resolve via GET /bots failed: {e}")
        return None
    meetings = body.get("meetings") if isinstance(body, dict) else body
    if not isinstance(meetings, list):
        return None
    for m in meetings:
        if isinstance(m, dict) and m.get("id") == meeting_id:
            nid = _first(m, "native_meeting_id", "native_id")
            if nid is None:
                # last resort: derive from the constructed URL (meet.google.com/<code>)
                url = m.get("constructed_meeting_url") or ""
                mres = re.search(r"meet\.google\.com/([a-z0-9-]+)", str(url).lower())
                nid = mres.group(1) if mres else (str(url).strip() or None)
            return (str(nid).strip() or None) if nid is not None else None
    # Not on the first page (GET /bots paginates via has_more) — log loudly rather
    # than guessing; a pilot box has few meetings, so this should not happen.
    if isinstance(body, dict) and body.get("has_more"):
        _log(f"WARN native-id resolve: meeting_id={meeting_id} not on first /bots page (has_more=true)")
    return None


def fetch_capture_nonce(client: httpx.Client, native_meeting_id: str) -> str | None:
    """NUM-1335: ask the orchestrator which invite's secret binds this meeting's
    capture. The orchestrator answers from the session that actually spawned the
    bot (a hostile duplicate invite whose spawn Vexa rejected is not eligible).
    None on any failure — the upload then goes out nonce-less and the backend
    refuses it, fail-closed; we log loudly because that capture is lost."""
    if not ORCHESTRATOR_BASE:
        _log("WARN ORCHESTRATOR_BASE unset — uploading without a capture nonce (backend will refuse)")
        return None
    headers = {"X-Numi-Orchestrator-Key": ORCHESTRATOR_KEY} if ORCHESTRATOR_KEY else {}
    try:
        r = client.get(
            f"{ORCHESTRATOR_BASE}/capture-binding",
            params={"native_meeting_id": native_meeting_id},
            headers=headers,
            timeout=15,
        )
        if r.status_code == 404:
            _log(
                f"WARN no capture binding for {native_meeting_id!r} (orchestrator lost the "
                "session, e.g. restart mid-meeting) — upload will be refused fail-closed"
            )
            return None
        r.raise_for_status()
        nonce = (r.json() or {}).get("capture_nonce")
        return str(nonce) if nonce else None
    except Exception as e:  # noqa: BLE001 — binding fetch is best-effort; backend stays the gate
        _log(f"WARN capture-binding fetch failed for {native_meeting_id!r}: {e}")
        return None


def upload_to_pipeline(
    client: httpx.Client, audio: bytes, title: str, ext: str = "wav",
    native_meeting_id: str | None = None, recording_id=None,
    capture_nonce: str | None = None,
) -> int:
    filename = f"capture.{ext}"
    content_type = "audio/wav" if ext == "wav" else "audio/webm"
    # NUM-1176: the native meeting id is what binds this capture to the workspace
    # that invited the bot. Without it the backend refuses the upload (422)
    # rather than landing the meeting in the token's workspace.
    # NUM-1191: the recording id makes the upload IDEMPOTENT. `seen` below is a
    # JSON file on this box and it regressed live (14 -> 13 ids across three
    # container restarts in four minutes), forwarding one recording twice and
    # minting two meeting rows. The backend keys the row on this id, so a second
    # forward updates that row instead of creating a twin.
    params = {"title": title}
    if native_meeting_id:
        params["native_meeting_id"] = native_meeting_id
    # NUM-1335: the nonce, not the (guessable) meeting id, is what the backend
    # binds the workspace on. Without it the upload is refused (422).
    if capture_nonce:
        params["capture_nonce"] = capture_nonce
    if recording_id is not None:
        params["recording_id"] = str(recording_id)
    r = client.post(
        f"{NUMI_UPLOAD_URL}/meetings/upload",
        headers={"Authorization": f"Bearer {NUMI_UPLOAD_TOKEN}"},
        params=params,
        files={"file": (filename, audio, content_type)},
        timeout=120,
    )
    return r.status_code


def report_capture_failure(
    client: httpx.Client, native_meeting_id: str, recording_id, reason: str,
    capture_nonce: str | None = None,
) -> int:
    """NUM-1176: tell the backend a capture was refused so the INVITER sees an
    honest failed meeting row instead of nothing. Log-only protection on this
    box looks identical to a broken product from the inviting workspace."""
    r = client.post(
        f"{NUMI_UPLOAD_URL}/meetings/capture-failed",
        headers={"Authorization": f"Bearer {NUMI_UPLOAD_TOKEN}"},
        json={
            "native_meeting_id": native_meeting_id,
            "capture_nonce": capture_nonce,
            "recording_id": str(recording_id),
            "reason": reason,
        },
        timeout=30,
    )
    return r.status_code


def _is_finished(rec: dict) -> bool:
    """A recording ready to forward. Vexa marks terminal state; be permissive and let
    finalize_master be the real gate (it 4xx's if not ready)."""
    status = _first(rec, "status", "state", default="")
    if isinstance(status, str) and status.lower() in {"recording", "processing", "pending", "active"}:
        return False
    return True


def _master_ready(rec: dict) -> tuple[bool, int | None]:
    """NUM-1158 finalize-race gate. LIVE INCIDENT (2026-07-23, meeting bya-gavt-oig):
    the recording flips to `completed` at meeting END (12:05:19) but the master is
    assembled by the finalizer ~30s LATER (12:05:48). Our poll fired inside that
    window, /raw served a partially-assembled master (241KB of a 2.4MB / 150s
    capture ≈ the first chunk), and the meeting transcribed as ONE sentence.

    Gate on the media entry's own finalization markers (v0.12.16 shape, proven
    live): `finalized_at` stamped and `assembled_chunk_count == chunk_count`.
    Absent keys (older shapes) gate nothing — finalize_master stays the fallback.
    Returns (ready, expected_file_size_bytes or None); the caller ALSO verifies
    the downloaded byte count against the expected size as a belt-and-braces
    check, retrying next poll on mismatch instead of forwarding a truncation."""
    audio_mf = None
    for mf in rec.get("media_files") or []:
        if isinstance(mf, dict) and (mf.get("type") or "audio") == "audio":
            audio_mf = mf
            break
    if audio_mf is None:
        return True, None
    expected = audio_mf.get("file_size_bytes")
    if "finalized_at" in audio_mf and not audio_mf.get("finalized_at"):
        return False, expected
    chunk_count = audio_mf.get("chunk_count")
    assembled = audio_mf.get("assembled_chunk_count")
    if chunk_count is not None and assembled is not None and assembled != chunk_count:
        return False, expected
    return True, expected


def _finalize_overdue(rec: dict) -> bool:
    """NUM-1700 escape hatch for the NUM-1158 gate's deadlock: Vexa v0.12.16 does
    not reliably auto-finalize a completed recording (live 2026-11-11: the e2e
    meeting sat `completed` with finalized_at=None for 18 min; 7 recordings on
    the old box sat that way for months). GET /master IS the finalizer
    (finalize-on-read, stamps finalized_by=recording_finalizer.master), and the
    gate blocks exactly that call — so without this, an un-stamped recording
    waits forever. Once a recording has been terminal for FINALIZE_GRACE_SEC,
    every chunk that will ever arrive has arrived; fall through to
    finalize_master and let the downloaded-bytes check keep guarding partial
    assembly. The upper age bound keeps a redeployed adapter from suddenly
    forwarding months-old never-finalized junk into the app as new meetings
    (the old box holds 7 such Jul-Sep sessions)."""
    ts_raw = next((rec.get(k) for k in
                   ("completed_at", "end_time", "finished_at", "created_at")
                   if rec.get(k)), None)
    if ts_raw is None:
        return False
    try:
        ts = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
    except ValueError:
        return False
    age = (datetime.now(timezone.utc) - ts).total_seconds()
    return FINALIZE_GRACE_SEC < age < FINALIZE_FORCE_MAX_AGE_SEC


def process_once(client: httpx.Client, seen: set) -> int:
    forwarded = 0
    for rec in list_recordings(client):
        rid = _first(rec, "id", "recording_id")
        if rid is None or rid in seen:
            continue
        if not _is_finished(rec):
            continue
        # NUM-1158 finalize-race gate: `completed` lands ~30s before the master is
        # assembled. Forward only a FINALIZED master; otherwise wait for next poll
        # (never mark seen — the recording is fine, just not ready).
        ready, expected_size = _master_ready(rec)
        if not ready:
            if not _finalize_overdue(rec):
                _log(f"recording {rid}: master not finalized yet — waiting for next poll")
                continue
            _log(
                f"recording {rid}: master never finalized {FINALIZE_GRACE_SEC}s after "
                f"terminal state — forcing finalize-on-read (NUM-1700)"
            )
        if not seen:  # log the shape once so we can confirm field names on first capture
            _log(f"first recording record shape: {json.dumps(rec)[:500]}")
        try:
            master = finalize_master(client, rid)
            media_file_id = _first(
                master, "media_file_id", "master_media_file_id", "id",
                default=_first(rec, "media_file_id", "id"),
            )
            audio = download_raw(client, rid, media_file_id)
            if expected_size and len(audio) != int(expected_size):
                # Belt-and-braces: the bytes we got are not the finalized master
                # (mid-assembly read or a route serving a single chunk). Forwarding
                # a truncation transcribes one sentence of a full meeting — retry.
                _log(
                    f"WARN recording {rid}: downloaded {len(audio)}B != finalized "
                    f"master {expected_size}B — partial read, retrying next poll"
                )
                continue
            sr, ch = _media_meta(rec)

            native_id = resolve_native_meeting_id(client, rec)
            # NUM-1335: the workspace binding travels as a per-invite secret,
            # fetched from the orchestrator session that spawned this bot.
            nonce = fetch_capture_nonce(client, native_id) if native_id else None

            # NUM-1158: refuse headerless compressed WebM BEFORE any PCM handling —
            # these bytes are not audio samples, so both the WAV wrap and the RMS
            # silence check below would operate on garbage (loud noise that Whisper
            # "transcribes"). Same honest-refusal path as the silence guard.
            if _looks_headerless_webm(audio):
                _log(
                    f"ERROR recording {rid}: /raw returned HEADERLESS compressed WebM "
                    f"({len(audio)}B, Cluster marker present, no EBML header) — NOT uploading. "
                    "The v012 record-chunker stored this chunk without its init segment; "
                    "wrapping it as PCM would feed white noise to Whisper (the 'Thank you.' "
                    "hallucination). Fix: Vexa pin >= v0.12.16 (per-chunk durable upload + "
                    "finalize-on-read). See deploy/vexa-bot/RUNBOOK.md §3."
                )
                reason = (
                    "The notetaker's recording was stored in an unreadable format "
                    "(a known Vexa v012 defect, fixed by the v0.12.16 upgrade). "
                    "No transcript could be produced. Please invite the notetaker again."
                )
                if native_id is None:
                    seen.add(rid)
                    save_state(seen)
                    _log(f"WARN recording {rid}: refused headerless capture has no native_meeting_id; failure is log-only")
                    continue
                code = report_capture_failure(client, native_id, rid, reason, capture_nonce=nonce)
                if 200 <= code < 300 or 400 <= code < 500:
                    seen.add(rid)
                    save_state(seen)
                    _log(f"reported headerless-webm capture {rid} -> /meetings/capture-failed {code}")
                else:
                    _log(f"ERROR capture-failed report for recording {rid} returned {code}; will retry next poll")
                continue

            payload, ext = _to_upload_bytes(audio, sr, ch)

            # NUM-1157: never upload a silent capture. A flat ~-91 dBFS PCM is what
            # Whisper turns into a fabricated "Thank you." meeting. Refuse it here
            # and log the real (NUM-1158) cause so on-call fixes the capture, not the
            # model. NUM-1176: log-only protection is invisible to the inviter, so
            # ALSO report the refusal to the backend, which lands an honest terminal
            # "no audio captured" meeting row in the inviting workspace. Only a
            # delivered (or unbindable, 4xx) report marks the recording seen — a
            # network blip retries next poll instead of silently vanishing.
            silent, dbfs = _is_silent_pcm(audio, ext)
            if silent:
                _log(
                    f"ERROR recording {rid}: capture is SILENT "
                    f"({dbfs:.1f} dBFS <= {_SILENCE_DBFS_FLOOR:.1f} floor) — NOT uploading. "
                    "Bot admitted but recorded no audio. The v012 bot is headful-under-Xvfb "
                    "and captures remote audio IN-PAGE (WebRTC track hook → Web Audio), NOT via "
                    "PulseAudio — so this is the in-page capture hook failing to attach, not a "
                    "dead sink. Diagnose the page-side capture (capture-bridge.ts / join timing / "
                    "DOM selectors), verify with volumedetect. See deploy/vexa-bot/RUNBOOK.md §3."
                )
                reason = (
                    f"No audio captured ({dbfs:.1f} dBFS, silence floor "
                    f"{_SILENCE_DBFS_FLOOR:.1f}). The notetaker joined but no meeting "
                    "audio reached the recorder. Check the notetaker and invite it again."
                )
                if native_id is None:
                    # Nothing to bind the failure to — log-only is all we have.
                    seen.add(rid)
                    save_state(seen)
                    _log(f"WARN recording {rid}: refused capture has no native_meeting_id; failure is log-only")
                    continue
                code = report_capture_failure(client, native_id, rid, reason, capture_nonce=nonce)
                if 200 <= code < 300 or 400 <= code < 500:
                    seen.add(rid)
                    save_state(seen)
                    if code >= 400:
                        _log(f"WARN capture-failed report for recording {rid} refused ({code}); no invite binding — log-only")
                    else:
                        _log(f"reported refused capture {rid} -> /meetings/capture-failed {code}")
                else:
                    _log(f"ERROR capture-failed report for recording {rid} returned {code}; will retry next poll")
                continue

            title = _first(rec, "meeting_title", "title", "name", default=f"Numi Notetaker — meeting {rid}")
            code = upload_to_pipeline(
                client, payload, title, ext,
                native_meeting_id=native_id, recording_id=rid,
                capture_nonce=nonce,
            )
            if code == 202:
                seen.add(rid)
                save_state(seen)
                forwarded += 1
                _log(f"forwarded recording {rid} ({len(audio)}B pcm -> {len(payload)}B {ext}) -> /meetings/upload 202")
            elif code == 422:
                # NUM-1176: the backend refuses a bot upload it cannot bind to an
                # invite — by design, so a capture can never land in the token's own
                # workspace (the Acme misdelivery). Unbindable is terminal (the invite
                # row either exists before the capture or never will): mark seen and
                # leave a LOUD trail instead of re-downloading the master forever.
                seen.add(rid)
                save_state(seen)
                cause = (
                    "recording JSON has no native_meeting_id (Vexa shape changed? "
                    "extend _native_meeting_id())"
                    if native_id is None
                    else f"no workspace invite matches native_meeting_id {native_id!r} "
                    "(bot spawned outside the invite flow, or a pre-NUM-1176 invite)"
                )
                _log(
                    f"ERROR recording {rid}: UNBOUND capture — backend refused the "
                    f"upload (422): {cause}. This capture will NOT appear in any workspace."
                )
            else:
                _log(f"ERROR upload for recording {rid} returned {code}; will retry next poll")
        except Exception as e:
            _log(f"ERROR processing recording {rid}: {e}; will retry next poll")
    return forwarded


def _require_config() -> None:
    missing = [k for k, v in {
        "VEXA_MEETING_API": VEXA_MEETING_API,
        "NUMI_UPLOAD_URL": NUMI_UPLOAD_URL,
        "NUMI_UPLOAD_TOKEN": NUMI_UPLOAD_TOKEN,
    }.items() if not v]
    if missing:
        _log(f"FATAL missing config: {', '.join(missing)}")
        sys.exit(2)
    if UPLOAD_EXT not in _ALLOWED_EXT:
        _log(f"FATAL UPLOAD_EXT '{UPLOAD_EXT}' not in whitelist {sorted(_ALLOWED_EXT)}")
        sys.exit(2)


def main() -> None:
    _require_config()
    seen = load_state()
    _log(f"started; {len(seen)} already-forwarded; polling {VEXA_MEETING_API} every {POLL_INTERVAL_SEC}s")
    with httpx.Client() as client:
        while True:
            try:
                process_once(client, seen)
            except Exception as e:
                _log(f"poll error (continuing): {e}")
            time.sleep(POLL_INTERVAL_SEC)


if __name__ == "__main__":
    main()
