#!/usr/bin/env python3
"""Seed real German cold-call transcripts from public YouTube demos.

Reads `data/seed/transcripts/de/manifest.json`, pulls audio for each clip via
yt-dlp (skipped if `<slug>.m4a` already exists), optionally trims a 3-5 min
excerpt via ffmpeg, transcribes through faster-whisper large-v3 (skipped if
`<slug>.json` already exists), then upserts one Call + Transcript row per
clip.

Idempotent: the call id is uuid5(NAMESPACE_URL, source_url), so re-runs do
not duplicate rows. Reruns also skip yt-dlp + Whisper for any clip whose
audio + transcript JSON is already cached.

Run inside the API container (which has faster-whisper + ffmpeg + the model
cache mounted):

    docker compose exec api python scripts/seed_german_transcripts.py

If yt-dlp is not installed inside the container, pre-pull audio on the host
(`yt-dlp -f 140 -x --audio-format m4a -o '<slug>.m4a' <url>`) into
`backend/data/seed/transcripts/de/` and the script will skip the pull and go
straight to transcription + DB insert.

Manifest fields:
    slug, source_url, title, channel, license_note            (required)
    excerpt_start_seconds, excerpt_duration_seconds            (optional —
        trims long clips with ffmpeg before transcription)
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.models.call import Call
from app.models.transcript import Transcript

logger = logging.getLogger("seed_german_transcripts")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

SEED_DIR = Path(__file__).resolve().parent.parent / "data" / "seed" / "transcripts" / "de"
MANIFEST_PATH = SEED_DIR / "manifest.json"
TRAINING_CATEGORY = "german_cold_call_demo"

# yt-dlp format fallback order. YouTube intermittently 403s some formats
# without a JS runtime; 139 (low-bitrate m4a) is usually still serveable.
_YT_DLP_FORMATS = ["bestaudio[ext=m4a]/bestaudio", "140", "139", "bestaudio"]

_whisper_model = None


def _load_manifest() -> list[dict]:
    if not MANIFEST_PATH.exists():
        raise FileNotFoundError(f"Manifest missing: {MANIFEST_PATH}")
    data = json.loads(MANIFEST_PATH.read_text())
    clips = data.get("clips", [])
    if not clips:
        raise ValueError(f"Manifest has no clips: {MANIFEST_PATH}")
    seen_slugs: set[str] = set()
    seen_urls: set[str] = set()
    for c in clips:
        for key in ("slug", "source_url", "title"):
            if not c.get(key):
                raise ValueError(f"Manifest clip missing {key!r}: {c}")
        if c["slug"] in seen_slugs:
            raise ValueError(f"Duplicate slug in manifest: {c['slug']}")
        if c["source_url"] in seen_urls:
            raise ValueError(f"Duplicate source_url in manifest: {c['source_url']}")
        seen_slugs.add(c["slug"])
        seen_urls.add(c["source_url"])
    return clips


def _pull_audio(slug: str, source_url: str) -> Path:
    """Download audio via yt-dlp to <slug>.m4a, no-op if already cached."""
    audio_path = SEED_DIR / f"{slug}.m4a"
    if audio_path.exists() and audio_path.stat().st_size > 0:
        logger.info("audio cache hit  %s", audio_path.name)
        return audio_path
    if shutil.which("yt-dlp") is None:
        raise RuntimeError(
            f"yt-dlp not installed and {audio_path.name} not present — "
            "pre-pull audio on the host or install yt-dlp in this environment."
        )
    last_err: Exception | None = None
    for fmt in _YT_DLP_FORMATS:
        logger.info("yt-dlp pull      %s  (format=%s)", slug, fmt)
        try:
            subprocess.run(
                [
                    "yt-dlp",
                    "-f", fmt,
                    "-x",
                    "--audio-format", "m4a",
                    "--audio-quality", "0",
                    "--no-playlist",
                    "-o", str(audio_path.with_suffix(".%(ext)s")),
                    source_url,
                ],
                check=True,
            )
            break
        except subprocess.CalledProcessError as exc:
            logger.warning("yt-dlp format %s failed for %s: %s", fmt, slug, exc)
            last_err = exc
    if not audio_path.exists():
        # yt-dlp may have produced a different ext — find it
        for cand in SEED_DIR.glob(f"{slug}.*"):
            if cand.suffix in {".m4a", ".mp3", ".wav", ".opus", ".ogg"}:
                return cand
        raise RuntimeError(f"yt-dlp could not retrieve audio for {slug}: {last_err}")
    return audio_path


def _maybe_trim(audio_path: Path, slug: str, clip: dict) -> Path:
    """If the manifest specifies an excerpt, produce a trimmed sidecar via ffmpeg."""
    start = clip.get("excerpt_start_seconds")
    duration = clip.get("excerpt_duration_seconds")
    if start is None and duration is None:
        return audio_path
    trimmed_path = SEED_DIR / f"{slug}.excerpt.m4a"
    if trimmed_path.exists() and trimmed_path.stat().st_size > 0:
        logger.info("excerpt cache    %s", trimmed_path.name)
        return trimmed_path
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg required for excerpt trimming but not installed")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(audio_path)]
    if start is not None:
        cmd.extend(["-ss", str(start)])
    if duration is not None:
        cmd.extend(["-t", str(duration)])
    cmd.extend(["-c", "copy", str(trimmed_path)])
    logger.info("ffmpeg trim      %s  (start=%s, dur=%s)", slug, start, duration)
    subprocess.run(cmd, check=True)
    return trimmed_path


def _get_whisper_model():
    global _whisper_model
    if _whisper_model is not None:
        return _whisper_model
    from faster_whisper import WhisperModel

    from app.core.config import settings

    compute_type = "float16" if settings.whisper_device == "cuda" else "int8"
    logger.info("loading whisper  large-v3 (%s/%s)", settings.whisper_device, compute_type)
    _whisper_model = WhisperModel("large-v3", device=settings.whisper_device, compute_type=compute_type)
    return _whisper_model


def _transcribe(audio_path: Path, slug: str) -> dict:
    """Transcribe audio via faster-whisper, cache result as <slug>.json."""
    transcript_path = SEED_DIR / f"{slug}.json"
    if transcript_path.exists() and transcript_path.stat().st_size > 0:
        logger.info("transcript hit   %s", transcript_path.name)
        return json.loads(transcript_path.read_text())

    model = _get_whisper_model()
    logger.info("transcribing     %s", audio_path.name)
    segments_iter, info = model.transcribe(str(audio_path), language="de", beam_size=5)
    segments: list[dict] = []
    texts: list[str] = []
    for seg in segments_iter:
        text = seg.text.strip()
        segments.append({
            "start": round(seg.start, 2),
            "end": round(seg.end, 2),
            "text": text,
        })
        texts.append(text)
    payload = {
        "language": "de",
        "duration_seconds": round(float(info.duration), 2) if info.duration else None,
        "full_text": " ".join(texts).strip(),
        "segments": segments,
    }
    transcript_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    logger.info("transcribed      %s  (%d segments, %.1fs)", slug, len(segments), payload["duration_seconds"] or 0.0)
    return payload


def _upsert_clip(db: Session, clip: dict, transcript_payload: dict) -> str:
    """Create or update one Call + Transcript pair keyed on uuid5(source_url)."""
    call_id = uuid.uuid5(uuid.NAMESPACE_URL, clip["source_url"])
    existing = db.query(Call).filter(Call.id == call_id).first()

    duration_seconds = transcript_payload.get("duration_seconds")
    duration_int = int(round(duration_seconds)) if duration_seconds else None

    if existing is None:
        # Stamp call_date on first insert so the row shows up under the default
        # "week" filter on the calls list. Preserved on later updates so reruns
        # remain deterministic.
        call = Call(
            id=call_id,
            rep_id=None,
            source="manual_upload",
            call_type="cold_call",
            status="done",
            duration_seconds=duration_int,
            call_date=datetime.now(timezone.utc),
            is_training_call=True,
            training_category=TRAINING_CATEGORY,
            training_title=clip["title"],
        )
        db.add(call)
        action = "insert"
    else:
        existing.source = "manual_upload"
        existing.call_type = "cold_call"
        existing.status = "done"
        existing.is_training_call = True
        existing.training_category = TRAINING_CATEGORY
        existing.training_title = clip["title"]
        if duration_int is not None:
            existing.duration_seconds = duration_int
        # Backfill call_date if missing (older rows seeded before this field
        # was set). Leave intact otherwise to keep reruns deterministic.
        if existing.call_date is None:
            existing.call_date = datetime.now(timezone.utc)
        action = "update"

    transcript_row = db.query(Transcript).filter(Transcript.call_id == call_id).first()
    if transcript_row is None:
        db.add(Transcript(
            id=uuid.uuid5(uuid.NAMESPACE_URL, clip["source_url"] + "#transcript"),
            call_id=call_id,
            language="de",
            full_text=transcript_payload["full_text"],
            segments=transcript_payload["segments"],
        ))
    else:
        transcript_row.full_text = transcript_payload["full_text"]
        transcript_row.segments = transcript_payload["segments"]
        transcript_row.language = "de"

    db.commit()
    return action


def main() -> None:
    clips = _load_manifest()
    logger.info("seeding %d German cold-call clips into calls + transcripts", len(clips))
    inserted = updated = 0
    failed: list[tuple[str, str]] = []

    for clip in clips:
        slug = clip["slug"]
        try:
            audio_path = _pull_audio(slug, clip["source_url"])
            audio_path = _maybe_trim(audio_path, slug, clip)
            transcript_payload = _transcribe(audio_path, slug)
            with SessionLocal() as db:
                action = _upsert_clip(db, clip, transcript_payload)
            if action == "insert":
                inserted += 1
            else:
                updated += 1
            logger.info("db %-6s      %s", action, slug)
        except Exception as exc:  # noqa: BLE001 — log per-clip and continue
            logger.exception("failed to seed clip %s", slug)
            failed.append((slug, str(exc)))

    logger.info("done. inserted=%d updated=%d failed=%d", inserted, updated, len(failed))
    if failed:
        for slug, err in failed:
            logger.error("  %s -> %s", slug, err)
        sys.exit(1)


if __name__ == "__main__":
    main()
