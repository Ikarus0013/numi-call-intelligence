"""German RAG retrieval parity: bge-m3 vs mistral-embed.

What "top-k overlap" has to mean here
-------------------------------------
NUM-1701 asks for "top-k overlap of `mistral-embed` retrieval vs the stored
bge-m3 vectors". Read literally that is a cross-space comparison — a query
vector from one model scored against document vectors from another — and it
does not measure parity, because cosine similarity between two unrelated
embedding spaces carries no meaning. Migration
`0056_reembed_transcripts_bge_m3_1024` says so in its own docstring about the
previous switch: "Any vectors written under the old model are
dimension-incompatible AND semantically incomparable".

So this module runs **two** checks, and the distinction is the point:

1. `in_space` — the real parity question. Re-embed the same corpus and the same
   queries in *each* space, retrieve top-k within each, and compare the
   returned transcript-id sets. High overlap means mistral-embed ranks our
   German corpus the way bge-m3 does, i.e. the retrieval half of the cutover is
   safe **provided the corpus is reindexed**.

2. `cross_space` — the probe for a live defect in NUM-1699. That PR concludes
   "`mistral-embed` is 1024-dim, the same width as bge-m3 ... every stored
   vector stays valid: **no reindex**." Width compatibility is necessary but
   not sufficient: identical width does not make two spaces comparable. If the
   `.env` flip lands without a reindex, `insights.query_insights` will embed
   the manager's German question with mistral-embed and rank it against
   bge-m3 document vectors. This check measures that configuration directly
   against the correct in-space bge-m3 ranking. Overlap near the random
   baseline is the finding: retrieval silently degrades to noise with no error,
   no 503, and a green `/healthz/model-vendors`.

The random baseline is reported alongside, because "overlap 1/5" means nothing
without it. For two independent k-subsets of n documents the expected
intersection is k*k/n, which on a ~28-row corpus with k=5 is ~0.9 — i.e. an
overlap of 1 is indistinguishable from chance, and on a corpus this small even
the in-space number needs its n stated next to it.

Queries
-------
`rag_queries.json` leads with the exact question used at the bge-m3 cutover
(`.github/workflows/num1049-embeddings-cutover.yml`, NUM-1049 acceptance step
5), so this is continuous with "the same queries used at the bge-m3 cutover".
The rest are German manager-RAG questions in the same register. They are
queries, not labels: no relevance judgements, so no human labelling.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.services import embeddings as embeddings_client
from evals.ab_parity.arms import ArmConfig, arm_overrides

logger = logging.getLogger(__name__)

QUERIES_PATH = Path(__file__).parent / "rag_queries.json"
DEFAULT_TOP_K = 5

# Length cap applied to **both** arms before embedding.
#
# Why a cap exists at all: arm A is TEI with `--auto-truncate`, which silently
# truncates over-length input; `mistral-embed` has no equivalent and returns
# 400. On the real corpus that asymmetry made retrieval parity unmeasurable —
# one over-length transcript (27,604 chars) aborted the whole comparison.
#
# Why it is applied symmetrically: truncating only the arm that rejects the
# input would compare arm A's full text against arm B's prefix, and any
# measured "disagreement" would then be an artefact of the harness feeding the
# two arms different documents. Both arms see the identical prefix, so the
# resulting deltas are attributable to the models.
#
# Why this number: NUM-1708 moved the cap into the production client
# (`settings.embeddings_max_input_chars`, see `embeddings._truncate` for the
# chars-per-token derivation), so the harness reads it from there instead of
# carrying a second constant. A gate measuring a different cap from the one the
# cutover ships would be measuring the wrong thing — the previous hard-coded
# 16,000 here was already 1,000 looser than what production now applies.
#
# The harness still caps *as well*, for two reasons the client cap does not
# cover: it is applied symmetrically and visibly to both arms before either
# call, and it keeps `truncated_n` / `longest_chars` computable from the corpus
# (the client only sees one text at a time).
#
# Capping does NOT make the over-length rejection disappear: it is still raised
# as a blocking note (see `run_rag_parity`), because a vendor arm that 400s on
# production-length windows is a cutover blocker whatever the retrieval numbers
# say. The cap buys measurement, not absolution.
DEFAULT_MAX_EMBED_CHARS = settings.embeddings_max_input_chars


class ArmEmbeddingError(RuntimeError):
    """One arm could not embed the real corpus.

    Carries the batch offset and the longest text in the failing batch, because
    the asymmetry that produces this is length-driven: arm A runs TEI with
    ``--auto-truncate`` (over-length input is silently truncated), while
    ``mistral-embed`` has no equivalent and rejects it outright. Reported as a
    blocking gate note rather than an exception so the run still produces a
    verdict.
    """

    def __init__(self, model: str, batch_start: int, longest_chars: int, cause: Exception):
        self.model = model
        self.batch_start = batch_start
        self.longest_chars = longest_chars
        self.cause = cause
        super().__init__(
            f"{model} failed to embed the batch at offset {batch_start} "
            f"(longest input {longest_chars} chars): {cause}"
        )


def load_queries(path: Path = QUERIES_PATH) -> list[dict[str, str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data["queries"])


def cosine(a: list[float], b: list[float]) -> float:
    """Pure-Python cosine. No numpy in the backend's dependency set, and the
    corpus is tens of rows, so an O(n*d) loop is irrelevant to runtime."""
    if len(a) != len(b):
        raise ValueError(f"cosine: dim mismatch {len(a)} vs {len(b)}")
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def top_k(
    query_vec: list[float], doc_vecs: dict[str, list[float]], k: int
) -> list[tuple[str, float]]:
    """Rank documents by cosine descending. Mirrors the `1 - (embedding <=>
    query)` ordering `insights.py` gets from pgvector's cosine distance."""
    scored = [(doc_id, cosine(query_vec, vec)) for doc_id, vec in doc_vecs.items()]
    # Tie-break on id so a corpus with duplicate texts ranks deterministically
    # and a "disagreement" is never just unstable sort order.
    scored.sort(key=lambda row: (-row[1], row[0]))
    return scored[:k]


def _embed_with_arm(arm: ArmConfig, texts: list[str], *, batch_size: int) -> list[list[float]]:
    """Embed via the production `embeddings.embed_texts` under `arm`'s config.

    Reusing the production function rather than hand-rolling an HTTP call is
    deliberate: it is the only way this check also validates NUM-1699's own
    open pre-check 2 ("confirm the raw HTTP field is `input`, not the SDK's
    `inputs`"). If Mistral rejects our wire format, it fails here rather than
    in production after the box is gone.

    Batched small: the NUM-1049 cutover found that posting full-length
    transcripts in one 32-item body made TEI on the shared CPU box drop the
    connection mid-request.
    """
    from app.services.embeddings import embed_texts

    out: list[list[float]] = []
    with arm_overrides(arm):
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            try:
                out.extend(embed_texts(batch))
            except Exception as exc:  # noqa: BLE001 - reported, not swallowed
                # An arm that cannot embed the real corpus is a FAIL verdict,
                # not a crashed run. Raising bare httpx errors out of here used
                # to kill the process before `cmd_report` ever ran, so the
                # workflow reported "GATE DID NOT RUN" and the actual finding
                # (arm B 400s on over-length transcripts) was invisible.
                raise ArmEmbeddingError(
                    arm.embeddings_model,
                    start,
                    max(len(t) for t in batch),
                    exc,
                ) from exc
    return out


@dataclass
class RagParityResult:
    corpus_n: int
    top_k: int
    queries: list[dict[str, Any]] = field(default_factory=list)
    dims: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    max_chars: int = DEFAULT_MAX_EMBED_CHARS
    truncated_n: int = 0
    longest_chars: int = 0
    # NUM-1708: what the production client itself reports having capped, as
    # distinct from `truncated_n` which the harness computes. They should agree;
    # a disagreement means the harness and the shipping client disagree about
    # the cap, which is the bug this field exists to expose.
    client_truncation: dict[str, int] = field(default_factory=dict)

    @property
    def random_baseline(self) -> float:
        """E[|intersection|] for two independent top-k subsets of n docs."""
        if not self.corpus_n:
            return 0.0
        return round(self.top_k * self.top_k / self.corpus_n, 3)


def _overlap(a: list[str], b: list[str]) -> dict[str, Any]:
    sa, sb = set(a), set(b)
    inter = sa & sb
    union = sa | sb
    return {
        "overlap_at_k": len(inter),
        "jaccard": round(len(inter) / len(union), 4) if union else 0.0,
        "same_top_1": bool(a and b and a[0] == b[0]),
        # Rank-weighted agreement: how much of each list's head is shared,
        # discounted by position. Catches "same 5 docs, reversed order", which
        # a set overlap of 5/5 would call perfect.
        "rank_agreement": round(_rank_agreement(a, b), 4),
    }


def _rank_agreement(a: list[str], b: list[str]) -> float:
    """Average over prefixes of |a[:i] ∩ b[:i]| / i (a simple precision@i mean).

    1.0 only when the two rankings agree position for position; degrades
    smoothly as shared documents move apart. Chosen over Kendall tau because
    the two lists are truncated top-k and generally are not permutations of
    each other, which leaves tau undefined without extra bookkeeping.
    """
    if not a or not b:
        return 0.0
    depth = min(len(a), len(b))
    return sum(
        len(set(a[:i]) & set(b[:i])) / i for i in range(1, depth + 1)
    ) / depth


def run_rag_parity(
    corpus: list[dict[str, Any]],
    arm_a: ArmConfig,
    arm_b: ArmConfig,
    *,
    k: int = DEFAULT_TOP_K,
    queries: list[dict[str, str]] | None = None,
    stored_vectors: dict[str, list[float]] | None = None,
    batch_size: int = 1,
    max_chars: int = DEFAULT_MAX_EMBED_CHARS,
) -> RagParityResult:
    """Compare retrieval between the two embedding spaces.

    `corpus` is `[{transcript_id, full_text}]`. `stored_vectors` are the real
    `transcripts.embedding` values; when supplied, the cross-space probe uses
    the actual production vectors rather than a fresh bge-m3 re-embed, so it
    reflects the exact state the `.env` flip would land in.
    """
    queries = queries or load_queries()
    result = RagParityResult(corpus_n=len(corpus), top_k=k, max_chars=max_chars)
    if not corpus:
        result.notes.append(
            "empty corpus — no transcripts with text in the DB; retrieval "
            "parity is unmeasurable, treat as FAIL not as pass"
        )
        return result

    ids = [row["transcript_id"] for row in corpus]
    raw_texts = [row["full_text"] for row in corpus]

    # Symmetric cap. Both arms get the identical prefix, so a disagreement is
    # a model difference and not the harness handing the arms different text.
    over_length = [t for t in raw_texts if len(t) > max_chars]
    result.truncated_n = len(over_length)
    result.longest_chars = max((len(t) for t in raw_texts), default=0)
    texts = [t[:max_chars] for t in raw_texts]

    if over_length:
        # Still blocking, but the reason changed with NUM-1708. The 400 is no
        # longer the live risk: `embeddings.embed_texts` caps every input, so
        # the cutover no longer fails closed on long meetings. What remains
        # blocking is that these transcripts are represented by a vector built
        # from a prefix, under a one-vector-per-transcript design — a retrieval
        # gap that predates the cutover and is not fixed by it.
        result.notes.append(
            f"TRUNCATED CORPUS: {len(over_length)}/{len(raw_texts)} transcripts "
            f"exceed the {max_chars}-char cap (longest "
            f"{result.longest_chars} chars). These are embedded from a prefix "
            f"in BOTH arms, so the comparison is valid but does NOT certify "
            f"the untruncated corpus. The cap is now applied by "
            f"embeddings.embed_texts itself (NUM-1708), so "
            f"{arm_b.embeddings_model} no longer 400s on them — but one vector "
            f"per transcript means the dropped tail is unsearchable either way; "
            f"chunking the transcript path is the open follow-up."
        )

    logger.info(
        "rag_parity: embedding %d docs + %d queries in both spaces "
        "(cap %d chars, %d doc(s) truncated)",
        len(ids),
        len(queries),
        max_chars,
        len(over_length),
    )
    # NUM-1708: zero the production client's own counters so what lands in the
    # report below is this run's cap activity and not a long-lived process's
    # accumulated total.
    embeddings_client.reset_truncation_stats()

    q_texts = [q["query"] for q in queries]
    try:
        docs_a = dict(zip(ids, _embed_with_arm(arm_a, texts, batch_size=batch_size)))
        docs_b = dict(zip(ids, _embed_with_arm(arm_b, texts, batch_size=batch_size)))
        q_a = _embed_with_arm(arm_a, q_texts, batch_size=batch_size)
        q_b = _embed_with_arm(arm_b, q_texts, batch_size=batch_size)
    except ArmEmbeddingError as exc:
        # A blocking note, not a traceback: `verdict_lines` turns every RAG note
        # into a gate-failing line, so this lands as a FAIL with the reason
        # attached instead of killing the process before the report is written.
        result.notes.append(
            f"{exc} — retrieval parity is unmeasurable because one arm cannot "
            f"embed the corpus even after both arms' inputs were capped at "
            f"{max_chars} chars. Length is therefore NOT the whole story here: "
            f"investigate the arm's wire format, credential, or rate limit "
            f"before reading anything into the cutover decision."
        )
        return result

    # NUM-1708: what the shipping client actually capped, recorded separately
    # from the harness's own `truncated_n`. If the client cap is the tighter of
    # the two, this is non-zero while `truncated_n` is 0 — i.e. the gate is
    # measuring shorter inputs than the harness thinks, which must be visible
    # in the report rather than inferred.
    _client = embeddings_client.truncation_stats()
    result.client_truncation = {
        "cap_chars": settings.embeddings_max_input_chars,
        "inputs_truncated": _client["truncations"],
        "chars_dropped": _client["chars_dropped"],
    }
    if _client["truncations"]:
        result.notes.append(
            f"embeddings client capped {_client['truncations']} input(s) at its "
            f"own {settings.embeddings_max_input_chars}-char limit "
            f"({_client['chars_dropped']} tail chars dropped, NUM-1708). This "
            f"is the cap the cutover actually ships, and it is tighter than the "
            f"harness's {max_chars}-char symmetric cap, so the overlap below is "
            f"measured on production-shaped input. Both arms still see "
            f"identical text, so the comparison stands."
        )

    dim_a = len(next(iter(docs_a.values())))
    dim_b = len(next(iter(docs_b.values())))
    result.dims = {
        arm_a.embeddings_model: dim_a,
        arm_b.embeddings_model: dim_b,
        "configured_embeddings_dim": settings.embeddings_dim,
    }
    if dim_a != dim_b:
        # Not a soft note: a width change means every stored vector and the
        # pgvector column must be re-dimensioned by a migration, which is far
        # beyond the ".env edit" NUM-1699 scopes the cutover as.
        result.notes.append(
            f"DIMENSION MISMATCH: {arm_a.embeddings_model}={dim_a} vs "
            f"{arm_b.embeddings_model}={dim_b}. The cutover is NOT an .env "
            f"edit — transcripts.embedding is vector({settings.embeddings_dim}) "
            f"and needs a new migration plus a full reindex."
        )
    if dim_b != settings.embeddings_dim:
        result.notes.append(
            f"{arm_b.embeddings_model} returns {dim_b} dims but EMBEDDINGS_DIM="
            f"{settings.embeddings_dim} and the column is vector("
            f"{settings.embeddings_dim}); writes would fail."
        )

    for query, qa, qb in zip(queries, q_a, q_b):
        rank_a = top_k(qa, docs_a, k)
        rank_b = top_k(qb, docs_b, k)
        row: dict[str, Any] = {
            "id": query.get("id"),
            "query": query["query"],
            "in_space": _overlap([d for d, _ in rank_a], [d for d, _ in rank_b]),
            "arm_a_top": [{"id": d, "sim": round(s, 4)} for d, s in rank_a],
            "arm_b_top": [{"id": d, "sim": round(s, 4)} for d, s in rank_b],
        }

        # Cross-space probe: mistral-embed query vs stored bge-m3 doc vectors,
        # i.e. precisely what shipping the .env flip without a reindex does.
        cross_docs = stored_vectors if stored_vectors else docs_a
        cross_docs = {d: v for d, v in cross_docs.items() if len(v) == len(qb)}
        if cross_docs:
            rank_cross = top_k(qb, cross_docs, k)
            row["cross_space"] = {
                "source": "stored transcripts.embedding"
                if stored_vectors
                else f"fresh {arm_a.embeddings_model} re-embed",
                "docs_compared": len(cross_docs),
                **_overlap([d for d, _ in rank_a], [d for d, _ in rank_cross]),
                "top": [{"id": d, "sim": round(s, 4)} for d, s in rank_cross],
            }
        else:
            row["cross_space"] = {
                "skipped": "no stored vectors of matching width to compare"
            }
        result.queries.append(row)

    return result


def summarize_rag(result: RagParityResult) -> dict[str, Any]:
    """Means across queries, plus the baseline needed to read them."""
    in_space = [q["in_space"] for q in result.queries]
    cross = [
        q["cross_space"] for q in result.queries if "overlap_at_k" in q.get("cross_space", {})
    ]

    def _mean(rows: list[dict[str, Any]], key: str) -> float | None:
        vals = [float(r[key]) for r in rows if key in r]
        return round(sum(vals) / len(vals), 4) if vals else None

    return {
        "corpus_n": result.corpus_n,
        "top_k": result.top_k,
        "queries_n": len(result.queries),
        "dims": result.dims,
        "random_baseline_overlap": result.random_baseline,
        # Reported next to the scores so no reader can take the deltas as a
        # statement about the full-length corpus.
        "embed_max_chars": result.max_chars,
        "docs_truncated": result.truncated_n,
        "longest_doc_chars": result.longest_chars,
        # NUM-1708: the cap the cutover actually ships, as reported by the
        # production client rather than inferred from the harness's own pass.
        "client_truncation": result.client_truncation,
        "in_space": {
            "mean_overlap_at_k": _mean(in_space, "overlap_at_k"),
            "mean_jaccard": _mean(in_space, "jaccard"),
            "mean_rank_agreement": _mean(in_space, "rank_agreement"),
            "same_top_1_rate": round(
                sum(1 for r in in_space if r.get("same_top_1")) / len(in_space), 4
            )
            if in_space
            else None,
        },
        "cross_space": {
            "mean_overlap_at_k": _mean(cross, "overlap_at_k"),
            "mean_jaccard": _mean(cross, "jaccard"),
            "same_top_1_rate": round(
                sum(1 for r in cross if r.get("same_top_1")) / len(cross), 4
            )
            if cross
            else None,
            "source": cross[0]["source"] if cross else None,
        },
        "notes": result.notes,
    }
