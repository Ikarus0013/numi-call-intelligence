#!/usr/bin/env python3
"""NUM-1080: seed a demo meeting workspace + preload the NL/DE/EN corpus.

The seed side of the sovereign meeting-assistant QA bundle (NUM-1064). It:

  1. reuses the "Acme Demo" workspace + manager/rep test accounts that
     scripts/seed_staging_demo.py already provisions (so QA is one login:
     manager@acme.test / demopass-local), and
  2. for each sample recording under ``<data-dir>/<lang>/*.m4a`` (nl, de, en):
     uploads the audio to the shared ``call-recordings`` MinIO bucket under
     ``meetings/<id>.<ext>`` (the SAME key layout the upload route uses),
     creates a ``Meeting`` row, and runs the REAL ``process_meeting`` pipeline
     (Whisper -> neutral speakers -> sovereign Gemma summary, NUM-1064/1068) so
     the transcript + grounded summary are pre-populated for QA.

Design notes:

- **Blobs never touch git.** The m4a are large and fair-use; they are NOT
  committed (see .gitignore). On staging the seed workflow ships them into the
  api container out-of-band and points ``--data-dir`` at them.
- **Idempotent.** A meeting's id is ``uuid5(workspace_id, "<lang>/<file>")`` so
  re-running never duplicates rows. The MinIO upload is skipped when the object
  already exists, and processing is skipped when the row is already ``done``
  (override with ``--reprocess``).
- **No non-sovereign fallback.** Processing goes through the shipped
  ``process_meeting`` unchanged; if ``MEETING_LLM_BASE_URL`` (the Hetzner Gemma
  endpoint) is unset the summary step raises rather than reaching for a US
  processor — exactly the guard the feature exists to make.

Run on staging (via the "Seed meeting demo corpus" workflow, or manually):

    docker compose exec -T api python scripts/seed_meetings.py --data-dir /tmp/seed

Done when a seeded workspace shows a finished summary for >=1 NL, >=1 DE and
>=1 EN meeting.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from minio import Minio
from minio.error import S3Error

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.scope import with_unscoped
from app.models.meeting import Meeting

# Reuse the staging-demo workspace + account upserts so the two seeds stay in
# lockstep (same workspace, same idempotent user/membership logic).
from seed_staging_demo import (  # noqa: E402
    DEMO_PASSWORD,
    SEED_USERS,
    WORKSPACE_NAME,
    _get_or_create_workspace,
    _upsert_membership,
    _upsert_user,
)

# Deterministic namespace for meeting ids so re-seeding is a no-op, not a
# duplicate. Fixed UUID (not uuid.NAMESPACE_URL) to keep the ids scoped to this
# seeder and stable across runs.
_MEETING_NS = uuid.UUID("6f3c1e2a-1080-4c64-9b0e-6d656574696e")

_BUCKET = "call-recordings"
_LANGUAGES = ("nl", "de", "en")
_ALLOWED_EXT = {"mp3", "mp4", "m4a", "wav", "webm"}

# Human-facing titles for the known corpus files. Anything not listed falls
# back to a derived "<LANG> · <slug>" title, so adding a clip needs no code
# change — this map only prettifies the demo labels.
_TITLE_OVERRIDES = {
    "beweging-tafelgesprek": "Tafelgesprek: beweging & gezondheid (NL panel)",
    "bnr-stagflatie": "BNR: stagflatie-debat (NL panel)",
    "bnr-lobbypanel": "BNR: lobbypanel (NL panel)",
    "espn-wk-praat": "ESPN WK-praat (NL panel)",
    "ongelooflijke-lubach": "De ongelooflijke podcast — Lubach (NL)",
    "lanz-precht-233": "Lanz & Precht #233 (DE Gespräch)",
    "zdf-13-fragen-generationen": "ZDF 13 Fragen: Generationen (DE Debatte)",
    "deutschen-beziehungsexperten": "Die deutschen Beziehungsexperten (DE)",
    "american-shade-roundtable": "American Shade roundtable (EN panel)",
    "bloomberg-ai-panel": "Bloomberg AI panel (EN panel)",
    "ign-uk-podcast-236": "IGN UK Podcast #236 (EN panel)",
}


def _get_minio() -> Minio:
    return Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=False,
    )


def _title_for(slug: str, lang: str) -> str:
    if slug in _TITLE_OVERRIDES:
        return _TITLE_OVERRIDES[slug]
    pretty = slug.replace("-", " ").replace("_", " ").strip().title()
    return f"{lang.upper()} · {pretty}"


def _discover(data_dir: str, languages: list[str], per_lang: int) -> list[dict]:
    """Return up to ``per_lang`` recordings per language, sorted by size (the
    smallest clips first — cheaper to transcribe on the shared CPU box)."""
    found: list[dict] = []
    for lang in languages:
        lang_dir = os.path.join(data_dir, lang)
        if not os.path.isdir(lang_dir):
            print(f"  ! no directory for lang '{lang}': {lang_dir}")
            continue
        candidates = []
        for name in os.listdir(lang_dir):
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            if ext not in _ALLOWED_EXT:
                continue
            path = os.path.join(lang_dir, name)
            candidates.append((os.path.getsize(path), name, path, ext))
        candidates.sort()  # smallest first
        if not candidates:
            print(f"  ! no audio files under {lang_dir}")
        for _size, name, path, ext in candidates[: max(0, per_lang)]:
            slug = name.rsplit(".", 1)[0]
            found.append(
                {
                    "lang": lang,
                    "slug": slug,
                    "filename": name,
                    "path": path,
                    "ext": ext,
                    "title": _title_for(slug, lang),
                }
            )
    return found


def _ensure_object(minio: Minio, key: str, path: str) -> bool:
    """Upload ``path`` to ``_BUCKET/key`` unless it already exists. Returns True
    when a fresh upload happened."""
    if not minio.bucket_exists(_BUCKET):
        minio.make_bucket(_BUCKET)
    try:
        minio.stat_object(_BUCKET, key)
        return False
    except S3Error as exc:
        if exc.code not in ("NoSuchKey", "NoSuchObject", "NotFound"):
            raise
    minio.fput_object(
        _BUCKET, key, path, content_type="audio/mp4"
    )
    return True


def _upsert_meeting(
    db, meeting_id: uuid.UUID, workspace_id: uuid.UUID,
    uploaded_by: uuid.UUID, title: str, key: str,
) -> Meeting:
    m = (
        db.query(Meeting)
        .filter(Meeting.id == meeting_id, Meeting.workspace_id == workspace_id)
        .first()
    )
    if m is None:
        m = Meeting(
            id=meeting_id,
            workspace_id=workspace_id,
            uploaded_by_user_id=uploaded_by,
            title=title,
            recording_key=key,
            status="pending",
        )
        db.add(m)
    else:
        # Keep the row pointing at the canonical key/title; do not clobber a
        # completed status here (that is what --reprocess is for).
        m.recording_key = key
        m.title = title
        m.workspace_id = workspace_id
    db.commit()
    return m


async def _transcribe_only(
    meeting_id: uuid.UUID, workspace_id: uuid.UUID
) -> None:
    """Phase 1 of the split pipeline: transcribe + diarize into neutral
    speakers, persist the transcript, and leave the row at ``summarizing``.

    Mirrors the first half of ``meeting_pipeline.process_meeting`` but makes NO
    summary call, so it runs with the Gemma service stopped and Whisper never
    shares the 3.7GB box with the LLM. Wrapped in ``with_unscoped()`` for the
    same reason process_meeting is: the ORM flush UPDATEs on the ``meetings``
    row carry only a PK filter and would otherwise trip the scope guard.
    """
    from app.services.coaching_v2 import diarization
    from app.services.transcription import _run_in_worker

    with SessionLocal() as db, with_unscoped():
        m = (
            db.query(Meeting)
            .filter(Meeting.id == meeting_id, Meeting.workspace_id == workspace_id)
            .first()
        )
        if m is None or not m.recording_key:
            print(
                f"    transcribe: meeting {meeting_id} missing or has no recording",
                file=sys.stderr,
            )
            return
        recording_key = m.recording_key
        m.status = "transcribing"
        db.commit()
        (_full, segments, lang, lang_conf, _a, _b) = await _run_in_worker(
            recording_key
        )
        try:
            diarized = diarization.diarize_segments(
                recording_key, list(segments), neutral_speakers=True
            )
        except Exception:
            diarized = [{**seg, "speaker": "Speaker 1"} for seg in segments]
        m.segments = diarized
        m.language_detected = lang
        m.language_confidence = lang_conf
        m.status = "summarizing"
        db.commit()
        print(f"    transcribed lang={lang} segments={len(diarized)}")


async def _summarize_only(
    meeting_id: uuid.UUID, workspace_id: uuid.UUID
) -> None:
    """Phase 2 of the split pipeline: summarize the persisted transcript on the
    sovereign LLM and mark the meeting ``done``.

    Whisper is never loaded in this process, so the ~2.6GB Gemma service has the
    box to itself. Never falls back to a non-sovereign LLM — that gate lives in
    ``summarize_meeting``.
    """
    from app.services import meeting_summary
    from app.services.meeting_pipeline import _now

    with SessionLocal() as db, with_unscoped():
        m = (
            db.query(Meeting)
            .filter(Meeting.id == meeting_id, Meeting.workspace_id == workspace_id)
            .first()
        )
        if m is None:
            print(f"    summarize: meeting {meeting_id} not found", file=sys.stderr)
            return
        if not m.segments:
            print(
                f"    summarize: meeting {meeting_id} has no transcript "
                "(run --stage transcribe first)",
                file=sys.stderr,
            )
            m.status = "error"
            m.error_reason = "no transcript for summary"
            db.commit()
            return
        try:
            summary = await meeting_summary.summarize_meeting(
                m.segments, language=m.language_detected or "nl"
            )
            m.summary = summary
            m.status = "done"
            m.processed_at = _now()
            db.commit()
            print(
                f"    summarized action_items={len(summary.get('action_items', []))} "
                f"decisions={len(summary.get('decisions', []))}"
            )
        except Exception as exc:
            m.status = "error"
            m.error_reason = str(exc)[:500] or exc.__class__.__name__
            db.commit()
            print(f"    summarize FAILED: {exc}", file=sys.stderr)


def main() -> int:
    default_data = os.path.join(
        os.path.dirname(__file__), "..", "data", "seed", "transcripts"
    )
    ap = argparse.ArgumentParser(description="Seed demo meetings (NUM-1080).")
    ap.add_argument(
        "--data-dir",
        default=default_data,
        help="Root holding <lang>/ subdirs of recordings (default: repo seed dir)",
    )
    ap.add_argument(
        "--languages",
        default=",".join(_LANGUAGES),
        help="Comma-separated language dirs to seed (default: nl,de,en)",
    )
    ap.add_argument(
        "--per-lang",
        type=int,
        default=1,
        help="How many recordings per language (default: 1 = done-criteria min)",
    )
    ap.add_argument(
        "--reprocess",
        action="store_true",
        help="Re-run process_meeting even if the row is already done",
    )
    ap.add_argument(
        "--skip-processing",
        action="store_true",
        help="Only upload + create rows; do not run the pipeline",
    )
    ap.add_argument(
        "--stage",
        choices=("all", "transcribe", "summarize"),
        default="all",
        help=(
            "Which pipeline half to run. The 3.7GB staging box cannot hold the "
            "Whisper worker (~2GB) and the resident Gemma service (~2.6GB) at "
            "once (OOM), so staging seeds in two passes: `transcribe` with gemma "
            "stopped, then `summarize` with gemma up and Whisper never loaded. "
            "`all` (default) runs the monolithic process_meeting for boxes that "
            "fit both."
        ),
    )
    args = ap.parse_args()

    languages = [s.strip() for s in args.languages.split(",") if s.strip()]
    data_dir = os.path.abspath(args.data_dir)
    print(f"data-dir: {data_dir}")
    print(f"languages: {languages}  per-lang: {args.per_lang}")

    recordings = _discover(data_dir, languages, args.per_lang)
    if not recordings:
        print("no recordings found; nothing to seed.", file=sys.stderr)
        return 2

    minio = _get_minio()
    db = SessionLocal()
    seeded: list[dict] = []
    try:
        ws = _get_or_create_workspace(db)
        ws_id = ws.id
        print(f"workspace: {ws.name} ({ws.id})")

        user_by_email = {}
        for spec in SEED_USERS:
            user = _upsert_user(db, spec["email"], spec["name"], spec["user_role"])
            _upsert_membership(db, ws.id, user.id, spec["member_role"])
            if user.active_workspace_id is None:
                user.active_workspace_id = ws.id
            user_by_email[spec["email"]] = user
        db.commit()

        # Attribute uploads to the manager account.
        uploader = user_by_email["manager@acme.test"]

        for rec in recordings:
            meeting_id = uuid.uuid5(
                _MEETING_NS, f"{ws.id}:{rec['lang']}/{rec['filename']}"
            )
            key = f"meetings/{meeting_id}.{rec['ext']}"
            fresh = _ensure_object(minio, key, rec["path"])
            print(
                f"[{rec['lang']}] {rec['filename']} -> {key} "
                f"({'uploaded' if fresh else 'already in MinIO'})"
            )
            _upsert_meeting(
                db, meeting_id, ws.id, uploader.id, rec["title"], key
            )
            seeded.append({**rec, "id": meeting_id})

        if not args.skip_processing:
            # Whisper is only loaded for the halves that transcribe. The
            # standalone script never runs the FastAPI startup that normally
            # warms the pool, so do it once here (torn down on process exit).
            if args.stage in ("all", "transcribe"):
                from app.services.transcription import init_whisper_model

                print("  initializing whisper worker pool …")
                init_whisper_model()

            for rec in seeded:
                m = (
                    db.query(Meeting)
                    .filter(
                        Meeting.id == rec["id"], Meeting.workspace_id == ws_id
                    )
                    .first()
                )
                if m is not None and m.status == "done" and not args.reprocess:
                    print(f"  skip processing {rec['id']} (already done)")
                    continue
                print(f"  {args.stage} {rec['lang']} {rec['id']} …")
                if args.stage == "all":
                    from app.services.meeting_pipeline import process_meeting

                    asyncio.run(process_meeting(rec["id"]))
                elif args.stage == "transcribe":
                    asyncio.run(_transcribe_only(rec["id"], ws_id))
                elif args.stage == "summarize":
                    asyncio.run(_summarize_only(rec["id"], ws_id))
    finally:
        db.close()

    # --- Report (fresh session so we read committed pipeline output) ---
    print("\n=== seeded meetings ===")
    print(f"workspace : {WORKSPACE_NAME}")
    print("login     : manager@acme.test / " + DEMO_PASSWORD)
    # The `transcribe` half succeeds at a persisted transcript (row left at
    # `summarizing`); only `summarize`/`all` require a finished summary. Grade
    # each stage against what it is responsible for producing.
    want_summary = args.stage in ("all", "summarize")
    ok_langs: set[str] = set()
    db = SessionLocal()
    try:
        for rec in seeded:
            m = (
                db.query(Meeting)
                .filter(Meeting.id == rec["id"], Meeting.workspace_id == ws_id)
                .first()
            )
            status = m.status if m else "missing"
            has_summary = bool(m and m.summary and (m.summary.get("summary")))
            has_transcript = bool(m and m.segments)
            done = (status == "done" and has_summary) if want_summary else has_transcript
            if done:
                ok_langs.add(rec["lang"])
            url = f"{settings.frontend_url}/meetings/{rec['id']}"
            print(
                f"  [{rec['lang']}] {status:12s} summary={'yes' if has_summary else 'no ':3s} "
                f"{rec['title']}\n        {url}"
            )
    finally:
        db.close()

    need = {l for l in ("nl", "de", "en") if l in languages}
    missing = need - ok_langs
    if args.skip_processing:
        print("\n--skip-processing: rows created, pipeline not run.")
        return 0
    if missing:
        goal = "finished summary" if want_summary else "transcript"
        print(
            f"\nINCOMPLETE: no {goal} yet for: {sorted(missing)}",
            file=sys.stderr,
        )
        return 1
    if want_summary:
        print("\nOK: finished summaries present for NL, DE and EN.")
    else:
        print("\nOK: transcripts present for NL, DE and EN (summary pending).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
