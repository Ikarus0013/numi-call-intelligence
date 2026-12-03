#!/usr/bin/env python3
"""Backfill the ``meeting_chunks`` retrieval corpus (NUM-1378).

Chat (NUM-1366) runs bge-m3 top-k over ``meeting_chunks`` — the per-passage
vector store built from a meeting's diarized segments. New meetings are indexed
automatically by the pipeline hook (``meeting_pipeline`` -> ``chunk_and_embed_
meeting``); this ops tool backfills meetings that finished before the hook
existed, or re-indexes after a chunker change.

Usage
-----
    # Index only meetings that have no chunks yet (default, resumable):
    python -m scripts.chunk_meetings

    # Re-chunk + re-embed every `done` meeting (e.g. after a chunker change):
    python -m scripts.chunk_meetings --all

    # Dry run — count work, embed nothing, write nothing:
    python -m scripts.chunk_meetings --dry-run

Requires EMBEDDINGS_BASE_URL (+ EMBEDDINGS_MODEL / EMBEDDINGS_API_KEY) at the
in-EU bge-m3 server. Runs across all workspaces via raw SQL, mirroring
``reindex_embeddings.py`` (the ORM scope guard only intercepts ORM statements).
"""

import argparse
import sys

import sqlalchemy as sa

from app.core.config import settings
from app.core.database import SessionLocal
from app.services.meeting_chunker import chunk_and_embed_meeting


def _fetch_meetings(db, only_missing: bool) -> list:
    # Only `done` meetings carry a usable transcript. `no_speech`/`error` rows
    # have nothing to ground answers on, so they never enter the corpus.
    where = "WHERE m.status = 'done' AND m.segments IS NOT NULL"
    if only_missing:
        where += (
            " AND NOT EXISTS "
            "(SELECT 1 FROM meeting_chunks mc WHERE mc.meeting_id = m.id)"
        )
    return db.execute(
        sa.text(
            f"SELECT m.id, m.workspace_id, m.segments, m.speaker_names "
            f"FROM meetings m {where} ORDER BY m.created_at"
        )
    ).fetchall()


def backfill(only_missing: bool, dry_run: bool) -> int:
    with SessionLocal() as db:
        rows = _fetch_meetings(db, only_missing)
        total = len(rows)
        print(
            f"[chunk_meetings] {total} meeting(s) to index "
            f"(model={settings.embeddings_model}, dim={settings.embeddings_dim}, "
            f"only_missing={only_missing}, dry_run={dry_run})",
            flush=True,
        )
        if dry_run or total == 0:
            return total

        indexed_meetings = 0
        indexed_chunks = 0
        for row in rows:
            n = chunk_and_embed_meeting(
                db,
                workspace_id=row.workspace_id,
                meeting_id=row.id,
                segments=row.segments,
                speaker_names=row.speaker_names,
            )
            indexed_meetings += 1
            indexed_chunks += n
            print(
                f"[chunk_meetings] {indexed_meetings}/{total} "
                f"(meeting {row.id}: {n} chunk(s))",
                flush=True,
            )
        print(
            f"[chunk_meetings] done: {indexed_meetings} meeting(s), "
            f"{indexed_chunks} chunk(s) embedded.",
            flush=True,
        )
        return indexed_meetings


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Re-chunk every `done` meeting, not just un-indexed ones.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Count the work, embed nothing, write nothing.",
    )
    args = parser.parse_args()

    if not settings.embeddings_base_url and not args.dry_run:
        print(
            "[chunk_meetings] EMBEDDINGS_BASE_URL is not set — point it at the "
            "in-EU bge-m3 server before running (NUM-1049/NUM-1326).",
            file=sys.stderr,
        )
        raise SystemExit(2)

    backfill(only_missing=not args.all, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
