#!/usr/bin/env python
"""Liveness probe for the configured embeddings endpoint (NUM-1704).

Why this exists. bge-m3 on the model box crash-looped **43,399 times over ~30
days** and nothing noticed. Every safeguard that was in place was working as
designed and still produced silence:

* ``restart: unless-stopped`` faithfully relooped a deterministic argv error.
  A restart policy converts a hard failure into an invisible one whenever the
  failure is not transient.
* the compose ``healthcheck`` correctly reported ``unhealthy``. Nothing on that
  box consumes container health.
* ``/healthz/model-vendors`` stayed green, because it reports *configuration*,
  not reachability.

The outage surfaced only because the NUM-1701 parity gate happens to pre-flight
both arm-A endpoints and its guard aborted. That guard was written to protect an
eval, not to watch prod.

What this probe asserts, and why each assertion is here:

1. ``EMBEDDINGS_BASE_URL`` is set. Unset is not a benign default: the backend
   raises ``EmbeddingsNotConfigured`` on every RAG call (deliberately, so it can
   never reach a US endpoint), so an unconfigured container is a *down* RAG
   path, not an idle one.
2. The call returns, through our real client. See the import note below.
3. One vector per input, in input order.
4. Each vector is exactly ``EMBEDDINGS_DIM`` wide. This is the assertion a TCP
   or ``/health`` check cannot make, and it is the one that catches the quiet
   failure mode: a server that is up but serving a different model writes
   vectors the ``transcripts.embedding`` pgvector column rejects (or, at equal
   width, silently accepts into an incomparable space).
5. Every component is a finite number. ``NaN``/``inf`` poison a cosine ranking
   without raising anywhere.
6. The vector has a non-zero norm, and two different inputs produce two
   different vectors. A stub, a warming model, or a half-initialized server can
   return correctly-shaped constant output; by cosine distance that ranks every
   document identically and the RAG path degrades with no error at all.

It runs INSIDE the api container against ``app.services.embeddings.embed_texts``
on purpose, rather than curling the endpoint itself. Two reasons:

* It then exercises the exact client, config, headers, timeout and NUM-1708
  input cap that production uses, from the same network namespace. A probe that
  re-implements the request can pass while the real caller fails. That is not
  hypothetical here: NUM-1708 found the parity gate asserting against *deployed*
  code while reporting on a branch, so a client-side change was unverifiable by
  construction.
* It reads ``EMBEDDINGS_BASE_URL`` from the live container env instead of
  hardcoding a host, so the check follows the endpoint. NUM-1700 moves bge-m3
  off ``model-box`` (192.0.2.10) onto the CX32 bot box; this probe needs no
  edit to keep covering it, and if the var is ever left pointing at the
  torn-down box it fails loudly on the first run after teardown. That is
  done-when #2 held by construction rather than by remembering.

Deliberate non-goal: there is no semantic assertion (e.g. "a paraphrase must
score closer than an unrelated sentence"). It would catch a subtly wrong model,
but it needs a similarity threshold nobody here has calibrated, and a flaky
threshold on a 15-minute cron trains people to ignore the alert. Alert
credibility is the whole point of this ticket, so the checks above are all
deterministic. Revisit only with measured margins.

Exit codes (``drift_alert.py`` convention):
    0  OK
    2  ALERT. The caller is expected to fail its run so a notification fires.
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

# Make `app` importable however this file is invoked. For `python
# scripts/probe_embeddings.py` the interpreter puts the SCRIPT's directory on
# sys.path, not the cwd, so `app` resolves only by accident of the image's
# editable install. Getting that wrong does not fail quietly: it reports
# `probe_import_failed`, which reads like an outage and sends someone to look
# at an endpoint that was fine. The backend root is this file's parent's
# parent. (Same sys.path[0] trap NUM-1708 hit from the other direction, where
# cwd=/app shadowed an overlay.)
_BACKEND_ROOT = str(Path(__file__).resolve().parents[1])
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

# Two inputs, deliberately different from each other, so check 6 can compare
# them. Short enough that the NUM-1708 cap never engages (a probe must not
# depend on truncation behaviour) and German because that is the corpus this
# endpoint actually serves.
PROBE_INPUTS = [
    "Der Vertrieb hat das Quartalsziel übertroffen.",
    "Die Kandidatin hat das Angebot abgelehnt.",
]

OK = 0
ALERT = 2


def _alert(reason: str, detail: str) -> int:
    """Print one greppable line the caller can lift straight into an alert."""
    print(f"ALERT: {reason}")
    print(f"  detail: {detail}")
    print(f"RESULT: alert reason={reason}")
    return ALERT


def main() -> int:
    # Imported inside main() so an import-time failure (a broken image, a bad
    # settings value) is reported as an ALERT with its traceback rather than
    # crashing with a bare stack and an exit code nothing distinguishes.
    try:
        from app.core.config import settings
        from app.services import embeddings
    except Exception as exc:  # pragma: no cover - import-time image breakage
        return _alert("probe_import_failed", f"{type(exc).__name__}: {exc}")

    base = settings.embeddings_base_url
    dim = settings.embeddings_dim
    model = settings.embeddings_model
    # Log the target on every run, pass or fail. After NUM-1700 this line is how
    # anyone answers "which endpoint is this check actually covering?" without
    # reading the workflow.
    print(f"endpoint: {base or '(unset)'}")
    print(f"model   : {model}")
    print(f"expected dim: {dim}")

    # 1. Configured at all.
    if not base.strip():
        return _alert(
            "not_configured",
            "EMBEDDINGS_BASE_URL is empty, so every insights/chat RAG call "
            "raises EmbeddingsNotConfigured. This is a down RAG path, not a "
            "default.",
        )

    # 2. The real client returns.
    started = time.monotonic()
    try:
        vectors = embeddings.embed_texts(list(PROBE_INPUTS))
    except Exception as exc:
        return _alert(
            "endpoint_unreachable_or_erroring",
            f"embed_texts({len(PROBE_INPUTS)} inputs) against {base} raised "
            f"{type(exc).__name__}: {exc}",
        )
    elapsed_ms = int((time.monotonic() - started) * 1000)
    print(f"latency : {elapsed_ms} ms")

    # 3. One vector per input.
    if len(vectors) != len(PROBE_INPUTS):
        return _alert(
            "wrong_vector_count",
            f"sent {len(PROBE_INPUTS)} inputs, got {len(vectors)} vectors",
        )

    # 4. Correct width. The assertion a reachability check cannot make.
    for i, vec in enumerate(vectors):
        if len(vec) != dim:
            return _alert(
                "wrong_dimension",
                f"vector {i} has {len(vec)} dims, expected EMBEDDINGS_DIM={dim} "
                f"(model={model}). A width mismatch means this endpoint is not "
                f"serving the model transcripts.embedding was indexed with.",
            )

    # 5. Finite numbers only.
    for i, vec in enumerate(vectors):
        for j, value in enumerate(vec):
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                return _alert(
                    "non_numeric_component",
                    f"vector {i}[{j}] is {type(value).__name__}: {value!r}",
                )
            if not math.isfinite(value):
                return _alert(
                    "non_finite_component",
                    f"vector {i}[{j}] is {value!r}. NaN/inf silently corrupts "
                    f"cosine ranking without raising in the RAG path.",
                )

    # 6. Not degenerate.
    for i, vec in enumerate(vectors):
        norm = math.sqrt(sum(v * v for v in vec))
        print(f"vector {i}: dim={len(vec)} norm={norm:.6f}")
        if norm == 0.0:
            return _alert(
                "zero_vector",
                f"vector {i} is all zeros. Correctly shaped and completely "
                f"unusable: cosine similarity is undefined and ranking "
                f"collapses.",
            )

    if vectors[0] == vectors[1]:
        return _alert(
            "degenerate_constant_output",
            "two different German inputs produced byte-identical vectors. The "
            "endpoint answers with the right shape but carries no signal "
            "(stub, warming, or half-initialized model), which ranks every "
            "document the same with no error anywhere.",
        )

    print(f"OK: {base} returns {len(vectors)} usable {dim}-dim vectors")
    print("RESULT: ok")
    return OK


if __name__ == "__main__":
    sys.exit(main())
