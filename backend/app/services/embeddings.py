"""Self-hosted multilingual embeddings for the insights manager-RAG path.

NUM-1049: replaces OpenAI ``text-embedding-3-small`` (US) with an in-EU,
OpenAI-compatible embeddings server (HuggingFace Text Embeddings Inference or
vLLM) serving ``bge-m3`` (1024-dim, strong multilingual / German). We speak the
OpenAI ``POST /v1/embeddings`` wire format over plain httpx so the ``openai``
SDK never touches this path — the sovereignty guarantee (control + locality)
now holds for RAG search too, not just audio / storage / transcription.

Configure via ``EMBEDDINGS_BASE_URL`` (server origin incl. ``/v1``) in
``app/core/config.py``. There is no hosted fallback: an unset base URL raises so
we never silently reach a US endpoint.

NUM-1708: every input is length-capped here, in our own client, before the POST
— see ``_truncate`` for the cap derivation and ``truncation_stats`` for the
counter. The cap is not an optimization, it is what makes this client portable:
bge-m3 only survives whole transcripts because TEI is launched with
``--auto-truncate`` (``deploy/model-box/embeddings-compose.yml``), which is a
*vendor flag*, and an OpenAI-compatible endpoint is free not to have one
(``mistral-embed`` does not, and 400s instead).

Read the cap as portability + observability, not as a cutover unblocker: the
CTO's 2026-10-07 decision on NUM-1698 keeps bge-m3 self-hosted and migrates
only summaries, so no embeddings swap is pending. That makes the trade in
``_truncate`` a deliberate, standing choice rather than a migration cost — we
cap tighter than TEI would, in exchange for a limit we own and can see. If a
reindex ever shows that tail-loss costing real recall, the lever is
``EMBEDDINGS_MAX_INPUT_CHARS``, not a code change.
"""

import logging
import threading

import httpx

from app.core.config import settings
from app.core.model_vendors import require_vendor_credentials

logger = logging.getLogger(__name__)

# Dimension is authoritative from config so it can never drift from the
# transcripts.embedding pgvector column (migration 0034 = vector(1024)).
EMBEDDING_DIM = settings.embeddings_dim

# NUM-1708: process-local truncation counters. No prometheus client in the
# backend dep set, so "the metric" is this plus the WARNING below; ops reads it
# via `truncation_stats()` at the end of a reindex run
# (`scripts/reindex_embeddings.py`). Lock-guarded because meeting_chunker calls
# embed_texts from a worker thread (`meeting_pipeline.py` runs the sync client
# under `run_in_executor`).
_stats_lock = threading.Lock()
_truncations = 0
_truncated_chars = 0


class EmbeddingsNotConfigured(RuntimeError):
    """Raised when no self-hosted embeddings endpoint is configured."""


def _require_base_url() -> str:
    base = settings.embeddings_base_url.rstrip("/")
    if not base:
        raise EmbeddingsNotConfigured(
            "EMBEDDINGS_BASE_URL is not set. The insights RAG path requires an "
            "in-EU OpenAI-compatible embeddings endpoint — today self-hosted "
            "BAAI/bge-m3 via HF Text Embeddings Inference (NUM-1049). Refusing "
            "to fall back to a hosted US endpoint."
        )
    # NUM-1699: bge-m3 on the private net needs no key, and the CTO ruling on
    # NUM-1698 keeps it self-hosted, so this is a no-op on today's topology. It
    # is here as the latch for a future ops-driven move to a metered vendor,
    # where an unset key 401s every RAG query and surfaces as empty insights
    # rather than an error. is_external_vendor() keeps it inert for 10.0.0.x.
    require_vendor_credentials(
        vendor="external embeddings endpoint",
        env_var="EMBEDDINGS_API_KEY",
        base_url=base,
        api_key=settings.embeddings_api_key,
    )
    return base


def truncation_stats() -> dict[str, int]:
    """How much tail this process has dropped at the cap (NUM-1708).

    ``truncations`` = inputs that hit the cap; ``chars_dropped`` = total tail
    characters discarded. Both are process-local and reset with
    ``reset_truncation_stats()``; they exist so a reindex run ends with a number
    instead of the silent tail-loss that ``--auto-truncate`` gave us.
    """
    with _stats_lock:
        return {"truncations": _truncations, "chars_dropped": _truncated_chars}


def reset_truncation_stats() -> None:
    """Zero the counters (start-of-run baseline for long-lived processes)."""
    global _truncations, _truncated_chars
    with _stats_lock:
        _truncations = 0
        _truncated_chars = 0


def _truncate(text: str) -> str:
    """Cap one input at ``settings.embeddings_max_input_chars``, loudly.

    Why a character cap and not a token cap: there is no tokenizer in the
    backend dependency set, and adding one (transformers / tiktoken, plus a
    model download) to bound a value we only need an upper estimate of is not
    worth the deploy weight. So the cap is in characters, chosen to sit under
    the 8,192-token input limit both models share even on a pessimistic
    characters-per-token assumption:

        15,000 chars / 2.5 chars-per-token = 6,000 tokens   (design target)
        15,000 chars / 2.0 chars-per-token = 7,500 tokens   (still under 8,192)

    2.5 is deliberately below what German actually measures. The transcript
    that triggered this ticket 400'd at 27,604 chars, which puts real German
    call text at roughly 3.4 chars/token or better against mistral-embed's
    tokenizer — so 15,000 chars is ~4,400 real tokens, a ~46% margin.

    Honest caveat, because the parity claim gets overstated: this cap is
    *tighter* than what TEI's ``--auto-truncate`` applies today (bge-m3 also
    cuts at 8,192 tokens, i.e. ~28k chars of German). The swap is therefore
    behaviour-identical in *kind*, not byte-identical — we drop tail that
    bge-m3 kept. That is the intended trade for a cap that holds on any
    OpenAI-compatible endpoint, and it is exactly what the counter measures:
    a non-trivial `truncations` count plus an in-space top-k overlap below the
    bge-m3 baseline is the documented trigger to prioritize chunking the
    transcript path (NUM-1707 decision, follow-up ticket #2).
    """
    global _truncations, _truncated_chars
    cap = settings.embeddings_max_input_chars
    if cap <= 0 or len(text) <= cap:
        return text

    dropped = len(text) - cap
    with _stats_lock:
        _truncations += 1
        _truncated_chars += dropped
    # WARNING, not INFO: under the current one-vector-per-transcript design
    # (NUM-1049) this is real retrieval signal being discarded, and it must be
    # greppable in a reindex log rather than buried at debug level.
    logger.warning(
        "embeddings: input truncated to the %d-char cap "
        "(original=%d chars, dropped=%d) model=%s. Tail is NOT represented in "
        "the vector (NUM-1708).",
        cap,
        len(text),
        dropped,
        settings.embeddings_model,
    )
    return text[:cap]


def _embed_one_batch(texts: list[str], base: str, headers: dict) -> list[list[float]]:
    """POST a single request whose input list is already within the batch cap."""
    resp = httpx.post(
        f"{base}/embeddings",
        json={"model": settings.embeddings_model, "input": texts},
        headers=headers,
        timeout=settings.embeddings_timeout_seconds,
    )
    try:
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        # httpx's own message carries only the status line, which made a real
        # NUM-1702 failure ("400 Bad Request" on an over-length window) take a
        # 26-minute CI run to even identify. The server's body says which input
        # it rejected and why, so surface it. Truncated because the body could
        # echo the submitted text back.
        #
        # Keyed off raise_for_status() rather than `resp.is_error` on purpose:
        # the tests mock the response, and every attribute of a MagicMock is
        # truthy, so an `is_error` check fires on mocked *successes* too.
        detail = resp.text[:500].replace("\n", " ")
        raise httpx.HTTPStatusError(
            f"embeddings {resp.status_code} from {base}/embeddings "
            f"(model={settings.embeddings_model}, batch={len(texts)}, "
            f"max_chars={max(len(t) for t in texts)}): {detail}",
            request=exc.request,
            response=resp,
        ) from exc
    payload = resp.json()
    # OpenAI-compatible servers may return data out of order; sort by index.
    # `index` is per-request, so this restores order *within* the batch; the
    # caller concatenates batches in slice order to recover global input order.
    data = sorted(payload["data"], key=lambda d: d["index"])
    return [item["embedding"] for item in data]


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed a batch of texts via the self-hosted OpenAI-compatible endpoint.

    Returns one vector per input, in input order. Empty input short-circuits
    without a network call.

    Two independent limits are enforced here, and this is the single choke
    point for both, so no caller can bypass either:

    - **Length** (NUM-1708): every input is capped by ``_truncate`` before the
      POST, so we never depend on a server-side ``--auto-truncate``.
    - **Count** (NUM-1703): the input is split into requests of at most
      ``settings.embeddings_max_batch_size`` items. Embedding servers cap inputs
      per request (TEI's ``max_client_batch_size`` is 32 on our box) and reject
      the whole call when it is exceeded — measured live, that is
      ``422 {"message": "batch size 81 > maximum allowed batch size 32", ...}``,
      not the 413 NUM-1703 originally assumed. This previously made every
      meeting longer than ~32 chunks un-embeddable.
    """
    if not texts:
        return []

    # Config check first: a run that never reaches the network must not leave
    # truncation counts behind as if work had happened.
    base = _require_base_url()
    texts = [_truncate(t) for t in texts]

    headers = {}
    if settings.embeddings_api_key:
        headers["Authorization"] = f"Bearer {settings.embeddings_api_key}"

    size = settings.embeddings_max_batch_size
    vectors: list[list[float]] = []
    for start in range(0, len(texts), size):
        vectors.extend(_embed_one_batch(texts[start : start + size], base, headers))

    if len(vectors) != len(texts):
        # A short response would otherwise be silently truncated by the `zip`
        # in our callers, persisting vectors against the wrong passages.
        raise RuntimeError(
            f"embeddings server returned {len(vectors)} vector(s) for "
            f"{len(texts)} input(s) across "
            f"{-(-len(texts) // size)} batch(es) of {size}"
        )
    return vectors


def embed_text(text: str) -> list[float]:
    """Embed a single text (query-time convenience for insights.py)."""
    return embed_texts([text])[0]
