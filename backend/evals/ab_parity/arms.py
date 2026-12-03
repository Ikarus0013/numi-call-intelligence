"""The two arms under test, and how to point production code at one of them.

Arm A is the status quo: self-hosted Ministral 3 8B on `model-box`
(192.0.2.10:8080, llama.cpp, OpenAI-compatible `/v1`). Arm B is the candidate:
`ministral-3-8b-25-12` on Mistral La Plateforme (Paris).

The point of the harness is that *production code* runs on both arms, not a
reimplementation of it. `app.services.meeting_summary.summarize_meeting()`
accepts an injected `client`, but the model id it sends comes from
`settings.meeting_llm_model` at call time, and the embeddings path
(`app.services.embeddings.embed_texts`) reads base URL / model / key from
`settings` with no injection seam at all. So the arm is applied by temporarily
overriding those `settings` attributes.

That is deliberate and it is why this lives in `evals/` rather than being
plumbed through production signatures: adding per-call endpoint overrides to the
production summary and embeddings paths would create a code path whose only
caller is an eval, and a way for a caller to aim the "sovereign" summary path at
an arbitrary endpoint. The override is process-local, restored on exit, and
never runs inside the API.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator

from app.core.config import settings


@dataclass(frozen=True)
class ArmConfig:
    """One hosting target for both the summary and the embeddings path."""

    name: str
    # Chat-completions endpoint for the meeting-summary path.
    llm_base_url: str
    llm_model: str
    llm_api_key: str
    # Embeddings endpoint for the RAG path.
    embeddings_base_url: str
    embeddings_model: str
    embeddings_api_key: str
    # La Plateforme answers in well under a second per summary window; the CPU
    # box takes minutes. One timeout for both would either strangle arm A or
    # let a hung arm B look like a slow box, so each arm carries its own.
    timeout_seconds: int = 900

    @property
    def is_vendor(self) -> bool:
        """True for a metered third party (needs a real key; 401 is possible)."""
        return "mistral.ai" in self.llm_base_url


# Defaults mirror `deploy/staging/docker-compose.yml` (arm A) and the cutover
# block in `cc-intelligence/docs/NUM-1699-eu-managed-model-endpoints.md` (arm B).
# Every field is env-overridable so the workflow can retarget without an edit.
ARM_A = ArmConfig(
    name="A-selfhosted-box",
    llm_base_url="http://192.0.2.10:8080/v1",
    llm_model="ministral-3-8b-2512",
    llm_api_key="sk-local",  # llama.cpp ignores it; TEI wants none
    embeddings_base_url="http://192.0.2.10:8081/v1",
    embeddings_model="BAAI/bge-m3",
    embeddings_api_key="",
    timeout_seconds=900,
)

ARM_B = ArmConfig(
    name="B-laplateforme",
    llm_base_url="https://api.mistral.ai/v1",
    llm_model="ministral-3-8b-25-12",
    llm_api_key="",  # must come from the environment; see arm_from_env
    embeddings_base_url="https://api.mistral.ai/v1",
    embeddings_model="mistral-embed",
    embeddings_api_key="",
    timeout_seconds=120,
)


def arm_from_env(base: ArmConfig, prefix: str) -> ArmConfig:
    """Overlay `{PREFIX}_*` env vars onto an arm default.

    e.g. `ARM_B_LLM_MODEL=mistral-small-4` retargets arm B's chat model. Keys
    are read from the environment rather than baked in: arm B's key is a real
    credential and must never reach the repo or a CI log.
    """

    def _get(suffix: str, current: str) -> str:
        return os.getenv(f"{prefix}_{suffix}", "") or current

    timeout = os.getenv(f"{prefix}_TIMEOUT_SECONDS", "")
    return ArmConfig(
        name=_get("NAME", base.name),
        llm_base_url=_get("LLM_BASE_URL", base.llm_base_url),
        llm_model=_get("LLM_MODEL", base.llm_model),
        llm_api_key=_get("LLM_API_KEY", base.llm_api_key),
        embeddings_base_url=_get("EMBEDDINGS_BASE_URL", base.embeddings_base_url),
        embeddings_model=_get("EMBEDDINGS_MODEL", base.embeddings_model),
        embeddings_api_key=_get("EMBEDDINGS_API_KEY", base.embeddings_api_key),
        timeout_seconds=int(timeout) if timeout.strip() else base.timeout_seconds,
    )


_OVERRIDDEN = (
    "meeting_llm_base_url",
    "meeting_llm_model",
    "meeting_llm_api_key",
    "meeting_llm_timeout_seconds",
    "embeddings_base_url",
    "embeddings_model",
    "embeddings_api_key",
)


@contextmanager
def arm_overrides(arm: ArmConfig) -> Iterator[ArmConfig]:
    """Point the production summary + embeddings paths at `arm`, then restore.

    Restores in a `finally` so a failed arm (the exact thing we are hunting)
    cannot leak its endpoint into the next arm's run and silently turn an A/B
    into an A/A. Not thread-safe or re-entrant by design — the runner is a
    single asyncio task per arm, and arms run sequentially.

    `embeddings_dim` is deliberately NOT overridden. Both models are 1024-dim,
    so a mismatch means a wrong `EMBEDDINGS_MODEL`, and the loud dimension
    assertion in `rag_parity` is the signal we want rather than a silent coerce.
    """
    previous = {name: getattr(settings, name) for name in _OVERRIDDEN}
    try:
        settings.meeting_llm_base_url = arm.llm_base_url
        settings.meeting_llm_model = arm.llm_model
        settings.meeting_llm_api_key = arm.llm_api_key
        settings.meeting_llm_timeout_seconds = arm.timeout_seconds
        settings.embeddings_base_url = arm.embeddings_base_url
        settings.embeddings_model = arm.embeddings_model
        settings.embeddings_api_key = arm.embeddings_api_key
        yield arm
    finally:
        for name, value in previous.items():
            setattr(settings, name, value)


def build_llm_client(arm: ArmConfig) -> Any:
    """An OpenAI-compatible async client for `arm`'s chat endpoint.

    Mirrors `meeting_summary._client()` but per-arm. Built here rather than
    letting `_client()` read the overridden settings so that an arm with a
    missing key fails on the HTTP call with a 401 we can *record as a result*,
    instead of tripping `_client()`'s "refusing to fall back" config guard and
    aborting the whole run.
    """
    from openai import AsyncOpenAI

    return AsyncOpenAI(
        base_url=arm.llm_base_url,
        api_key=arm.llm_api_key or "missing-key",
        timeout=arm.timeout_seconds,
    )
