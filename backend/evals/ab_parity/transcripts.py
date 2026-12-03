"""Transcript source: real meetings out of the staging DB, no new labelling.

NUM-1701 Done-when: "Transcript source: real meetings from the staging DB, no
new human labelling." Exported fixtures reuse the existing
`meeting_summary_eval.Fixture` shape so the same loader and the same judge work
on them unchanged.

Why export to a file instead of querying inside the A/B runner
--------------------------------------------------------------
Two reasons, one hard and one practical:

* **Reachability.** The staging DB is bound to `127.0.0.1:5432` on the *app*
  box (`deploy/staging/docker-compose.yml`), so it is reachable only from
  there. The app box can reach both arms (it already serves production
  summaries off 192.0.2.10:8080 over the private net, and La Plateforme over
  the public internet), so in practice export and A/B can run in one job on
  the `numi-staging` runner. But keeping them separable means the A/B half can
  still run from anywhere that has both endpoints if that ever stops being
  true.
* **Reproducibility.** The A/B is a paired comparison. If each arm re-queried
  the DB it could get a different meeting set (new meetings land continuously),
  which would silently unpair the comparison. Freezing the set to a file makes
  the pairing structural rather than hoped-for.

Privacy
-------
These are real customer meeting transcripts. The export directory is
git-ignored and never committed; CI keeps it as a short-retention artifact. The
report carries scores only unless `--include-samples` is passed. Do not move
exported fixtures into `evals/meeting_fixtures/`: that directory feeds the
NUM-1062 `--check` gate, and dropping reference-less transcripts into it would
turn a hard-failing gate into one that scores `extraction` against an empty
reference set.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from evals.meeting_summary_eval import Fixture

logger = logging.getLogger(__name__)

# A meeting needs enough substance for the rubric to discriminate. Below this a
# transcript is usually a test upload or a near-silent clip, where both arms
# trivially agree and the pair contributes noise rather than signal.
MIN_SEGMENTS = 8
MIN_TRANSCRIPT_CHARS = 1200


def _segment_chars(segments: list[dict[str, Any]]) -> int:
    return sum(len((s.get("text") or "").strip()) for s in segments)


def export_from_db(
    out_dir: Path,
    *,
    limit: int = 12,
    languages: tuple[str, ...] | None = None,
    min_segments: int = MIN_SEGMENTS,
    min_chars: int = MIN_TRANSCRIPT_CHARS,
) -> list[Path]:
    """Write the N most recent substantive done meetings as fixture JSON.

    Raw `sa.text()` on purpose: this reads across every workspace, and the ORM
    workspace-scope guard only intercepts ORM Select/Update/Delete, not textual
    SQL. Same pattern as `app/services/insights.py` and
    `scripts/reindex_embeddings.py`. Read-only.
    """
    import sqlalchemy as sa

    from app.core.database import SessionLocal

    out_dir.mkdir(parents=True, exist_ok=True)

    # `status = 'done'` means the pipeline persisted a summary, i.e. the
    # transcript is one production already judged good enough to summarize.
    # Over-fetch, then filter on substance in Python: segment count and total
    # text live inside a JSONB array, and jsonb_array_length alone would still
    # admit a long run of empty-text segments.
    sql = """
        SELECT id, title, language_detected, duration_seconds,
               is_sample, diarization_degraded, segments
        FROM meetings
        WHERE status = 'done'
          AND segments IS NOT NULL
          AND jsonb_array_length(segments) >= :min_segments
        ORDER BY created_at DESC
        LIMIT :fetch
    """
    with SessionLocal() as db:
        rows = db.execute(
            sa.text(sql),
            {"min_segments": min_segments, "fetch": max(limit * 4, 40)},
        ).fetchall()

    written: list[Path] = []
    skipped_short = 0
    skipped_lang = 0
    for row in rows:
        if len(written) >= limit:
            break
        segments = list(row.segments or [])
        if _segment_chars(segments) < min_chars:
            skipped_short += 1
            continue
        language = (row.language_detected or "").lower() or "unknown"
        if languages and language not in languages:
            skipped_lang += 1
            continue

        fixture = {
            "fixture_id": f"meeting-{row.id}",
            "language": language,
            # True so the shared `load_fixtures()` filter keeps it. These never
            # live in meeting_fixtures/ (see module docstring).
            "is_corpus": True,
            "segments": segments,
            # No gold set exists and NUM-1701 forbids new labelling. The A/B
            # runner fills these in per meeting from the *pooled* extractions
            # of both arms; see summary_ab.pooled_references.
            "reference_action_items": [],
            "reference_decisions": [],
            "_meta": {
                "meeting_id": str(row.id),
                "duration_seconds": row.duration_seconds,
                "is_sample": bool(row.is_sample),
                "diarization_degraded": bool(row.diarization_degraded),
                "segment_count": len(segments),
                "transcript_chars": _segment_chars(segments),
            },
        }
        path = out_dir / f"{fixture['fixture_id']}.json"
        path.write_text(
            json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        written.append(path)

    logger.info(
        "export_from_db: wrote %d fixture(s) to %s (candidates=%d, "
        "skipped_short=%d, skipped_language=%d)",
        len(written),
        out_dir,
        len(rows),
        skipped_short,
        skipped_lang,
    )
    return written


def load_transcript_fixtures(directory: Path) -> list[Fixture]:
    """Load exported fixtures, sorted for a stable paired order.

    Uses the shared `Fixture` dataclass so anything that already judges a
    NUM-1062 fixture judges these too. `_meta` is ignored by `from_path`.
    """
    paths = sorted(p for p in directory.glob("*.json") if not p.name.startswith("_"))
    fixtures = [Fixture.from_path(p) for p in paths]
    return [f for f in fixtures if f.is_corpus]


def export_rag_corpus(limit: int = 500) -> list[dict[str, Any]]:
    """Fetch `(transcript_id, full_text)` rows for the RAG parity check.

    Mirrors the row set `insights.query_insights` searches: transcripts with
    text. Unlike that path we do NOT filter on `embedding IS NOT NULL`, because
    the parity check re-embeds the corpus in both spaces itself and must not be
    limited to whatever the last reindex happened to fill.
    """
    import sqlalchemy as sa

    from app.core.database import SessionLocal

    with SessionLocal() as db:
        rows = db.execute(
            sa.text(
                """
                SELECT t.id AS transcript_id, t.full_text,
                       (t.embedding IS NOT NULL) AS has_stored_embedding
                FROM transcripts t
                WHERE t.full_text IS NOT NULL AND t.full_text <> ''
                ORDER BY t.created_at
                LIMIT :limit
                """
            ),
            {"limit": limit},
        ).fetchall()
    return [
        {
            "transcript_id": str(r.transcript_id),
            "full_text": r.full_text,
            "has_stored_embedding": bool(r.has_stored_embedding),
        }
        for r in rows
    ]


def fetch_stored_embeddings(transcript_ids: list[str]) -> dict[str, list[float]]:
    """Read the *stored* `transcripts.embedding` vectors (written by bge-m3).

    Needed for the cross-space probe in `rag_parity`: the thing NUM-1699's "same
    width, so no reindex" claim implies is a `mistral-embed` query vector being
    compared against these bge-m3 document vectors. pgvector renders as
    `'[0.1,0.2,...]'`, so parse rather than trust a driver cast.
    """
    import sqlalchemy as sa

    from app.core.database import SessionLocal

    if not transcript_ids:
        return {}
    with SessionLocal() as db:
        rows = db.execute(
            sa.text(
                """
                SELECT id, embedding::text AS emb
                FROM transcripts
                WHERE id = ANY(CAST(:ids AS uuid[])) AND embedding IS NOT NULL
                """
            ),
            {"ids": "{" + ",".join(transcript_ids) + "}"},
        ).fetchall()
    out: dict[str, list[float]] = {}
    for row in rows:
        text = (row.emb or "").strip()
        if not text.startswith("["):
            continue
        out[str(row.id)] = [float(x) for x in text[1:-1].split(",") if x.strip()]
    return out
