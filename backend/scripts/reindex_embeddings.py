#!/usr/bin/env python3
"""Re-index transcripts.embedding on the self-hosted bge-m3 model (NUM-1049).

The insights manager-RAG path (app/services/insights.py) searches
``transcripts.embedding`` (pgvector) with cosine distance. NUM-1049 moves that
column off OpenAI text-embedding-3-small (1536-dim, US) to a self-hosted in-EU
bge-m3 server (1024-dim); migration 0041 re-dimensions the column and drops any
stale vectors. This ops tool backfills the column on the new model so search
returns results again (insights.py filters on ``embedding IS NOT NULL``).

Vectors are dimension- and model-incompatible across the switch, so a full
re-embed is required — there is no incremental "top up" from the old model.

Usage
-----
    # Backfill only rows missing an embedding (default, resumable):
    python -m scripts.reindex_embeddings

    # Force a full re-embed of every transcript (e.g. after a model change):
    python -m scripts.reindex_embeddings --all

    # Dry run — count work, embed nothing, write nothing:
    python -m scripts.reindex_embeddings --dry-run

Requires EMBEDDINGS_BASE_URL (+ EMBEDDINGS_MODEL / EMBEDDINGS_API_KEY) to point
at the in-EU embeddings server. This job runs across all workspaces via raw SQL
(the ORM workspace-scope guard only intercepts ORM Select/Update/Delete, not
``sa.text()`` — same pattern insights.py uses).
"""

import argparse
import sys

import sqlalchemy as sa

from app.core.config import settings
from app.core.database import SessionLocal
from app.services.embeddings import (
    embed_texts,
    reset_truncation_stats,
    truncation_stats,
)


def _fetch_rows(db, only_missing: bool) -> list:
    where = "WHERE full_text IS NOT NULL AND full_text <> ''"
    if only_missing:
        where += " AND embedding IS NULL"
    return db.execute(
        sa.text(f"SELECT id, full_text FROM transcripts {where} ORDER BY created_at")
    ).fetchall()


def reindex(batch_size: int, only_missing: bool, dry_run: bool) -> int:
    with SessionLocal() as db:
        rows = _fetch_rows(db, only_missing)
        total = len(rows)
        print(
            f"[reindex] {total} transcript(s) to embed "
            f"(model={settings.embeddings_model}, dim={settings.embeddings_dim}, "
            f"max_input_chars={settings.embeddings_max_input_chars}, "
            f"only_missing={only_missing}, dry_run={dry_run})",
            flush=True,
        )
        if dry_run or total == 0:
            return total

        # NUM-1708: baseline the cap counters so the line printed below is this
        # run's tail-loss, not whatever the process accumulated earlier.
        reset_truncation_stats()
        done = 0
        for start in range(0, total, batch_size):
            batch = rows[start : start + batch_size]
            vectors = embed_texts([r.full_text for r in batch])
            for row, vector in zip(batch, vectors):
                if len(vector) != settings.embeddings_dim:
                    raise SystemExit(
                        f"[reindex] embedding dim {len(vector)} != configured "
                        f"{settings.embeddings_dim} for transcript {row.id}. "
                        f"Check EMBEDDINGS_MODEL / EMBEDDINGS_DIM vs migration 0041."
                    )
                db.execute(
                    sa.text(
                        "UPDATE transcripts SET embedding = CAST(:emb AS vector) "
                        "WHERE id = :id"
                    ),
                    {"emb": str(vector), "id": str(row.id)},
                )
            db.commit()
            done += len(batch)
            print(f"[reindex] {done}/{total}", flush=True)

        # NUM-1708 acceptance: the truncation count must be inspectable after a
        # reindex, because one vector per transcript means a truncated tail is
        # retrieval signal that is simply gone. A non-trivial share here is the
        # documented trigger to chunk the transcript path (NUM-1707 follow-up).
        stats = truncation_stats()
        print(
            f"[reindex] truncated {stats['truncations']}/{total} transcript(s) "
            f"at the {settings.embeddings_max_input_chars}-char cap "
            f"({stats['chars_dropped']} tail chars dropped)",
            flush=True,
        )
        return done


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Re-embed every transcript, not just rows missing an embedding.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=32,
        help="Texts per embeddings request (default: 32).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Count the work, embed nothing, write nothing.",
    )
    args = parser.parse_args()

    if not settings.embeddings_base_url and not args.dry_run:
        print(
            "[reindex] EMBEDDINGS_BASE_URL is not set — point it at the in-EU "
            "embeddings server before running (NUM-1049).",
            file=sys.stderr,
        )
        raise SystemExit(2)

    reindex(
        batch_size=args.batch_size,
        only_missing=not args.all,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
