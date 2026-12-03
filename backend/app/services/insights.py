import logging
import uuid
from typing import Any

import sqlalchemy as sa

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.llm_client import chat_sync  # NUM-1046: central LLM wrapper
from app.services.embeddings import embed_text

logger = logging.getLogger(__name__)

_RAG_SYSTEM_PROMPT = """Du bist ein Analyse-Assistent für Vertriebsgespräche.
Beantworte die Frage des Managers ausschließlich auf Basis der bereitgestellten Gesprächstranskripte.
Antworte auf Deutsch. Sei präzise und nenne konkrete Beispiele aus den Transkripten."""


def query_insights(
    question: str,
    top_k: int,
    rep_id: uuid.UUID | None,
) -> dict[str, Any]:
    question_embedding = embed_text(question)
    embedding_str = str(question_embedding)

    with SessionLocal() as db:
        # Build similarity search scoped to rep (if rep role) or all (if manager)
        if rep_id is not None:
            rows = db.execute(
                sa.text("""
                    SELECT
                        t.id AS transcript_id,
                        t.call_id,
                        t.full_text,
                        r.name AS rep_name,
                        c.call_date,
                        1 - (t.embedding <=> CAST(:emb AS vector)) AS similarity
                    FROM transcripts t
                    JOIN calls c ON c.id = t.call_id
                    LEFT JOIN users r ON r.id = c.rep_id
                    WHERE t.embedding IS NOT NULL
                      AND c.rep_id = :rep_id
                    ORDER BY t.embedding <=> CAST(:emb AS vector)
                    LIMIT :top_k
                """),
                {"emb": embedding_str, "rep_id": str(rep_id), "top_k": top_k},
            ).fetchall()
        else:
            rows = db.execute(
                sa.text("""
                    SELECT
                        t.id AS transcript_id,
                        t.call_id,
                        t.full_text,
                        r.name AS rep_name,
                        c.call_date,
                        1 - (t.embedding <=> CAST(:emb AS vector)) AS similarity
                    FROM transcripts t
                    JOIN calls c ON c.id = t.call_id
                    LEFT JOIN users r ON r.id = c.rep_id
                    WHERE t.embedding IS NOT NULL
                    ORDER BY t.embedding <=> CAST(:emb AS vector)
                    LIMIT :top_k
                """),
                {"emb": embedding_str, "top_k": top_k},
            ).fetchall()

    if not rows:
        return {
            "answer": "Keine relevanten Gespräche gefunden.",
            "source_calls": [],
        }

    context_parts = []
    source_calls = []
    for row in rows:
        excerpt = row.full_text[:500] if row.full_text else ""
        call_date_str = row.call_date.isoformat() if row.call_date else "unbekannt"
        context_parts.append(
            f"--- Gespräch (Rep: {row.rep_name or 'unbekannt'}, Datum: {call_date_str}) ---\n{excerpt}"
        )
        source_calls.append({
            "call_id": str(row.call_id),
            "rep_name": row.rep_name or "unbekannt",
            "date": call_date_str,
            "excerpt": excerpt[:200],
        })

    context = "\n\n".join(context_parts)
    user_message = f"Frage: {question}\n\nRelevante Gesprächstranskripte:\n\n{context}"

    message = chat_sync(
        model=settings.llm_model_scoring,
        max_tokens=1024,
        system=_RAG_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_message}],
    )
    answer = message.content[0].text

    return {"answer": answer, "source_calls": source_calls}
